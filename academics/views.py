from datetime import date

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.models import User
from exams.models import Exam
from exams.views import client_ip, teacher_required

from . import services
from .forms import LessonForm, RecordForm
from .models import (Attendance, Enrollment, Grade, GradeChange, Lesson, Offering, StudentRecord,
                     StudyGroup, Term)
from .services import StudyError


def admin_required(view):
    @login_required
    def wrapper(request, *args, **kwargs):
        if not request.user.is_admin:
            raise PermissionDenied
        return view(request, *args, **kwargs)
    wrapper.__name__ = view.__name__
    wrapper.__doc__ = view.__doc__
    return wrapper


def _term(request):
    terms = list(Term.objects.all())
    pk = request.GET.get("term")
    chosen = next((t for t in terms if str(t.pk) == pk), None) if pk else None
    return chosen or Term.current(), terms


def _offering(request, pk) -> Offering:
    offering = get_object_or_404(Offering.objects.select_related("subject", "teacher", "term"), pk=pk)
    if not services.can_edit(request.user, offering):
        raise PermissionDenied
    return offering


# ---------- Журнал (преподаватель) ----------

@teacher_required
def journal_list(request):
    term, terms = _term(request)
    qs = Offering.objects.filter(term=term).select_related("subject", "teacher").prefetch_related("groups")
    if not request.user.is_admin:
        qs = qs.filter(teacher=request.user)
    qs = qs.annotate(n_students=Count("enrollments", distinct=True),
                     n_lessons=Count("lessons", distinct=True))
    today = timezone.localdate()
    todays = [s for s in services.slots_for(teacher=request.user, term=term)
              if s.weekday == today.isoweekday()] if term else []
    for s in todays:
        s.time = services.PAIR_TIMES.get(s.pair)
    return render(request, "academics/journal_list.html", {
        "term": term, "terms": terms, "offerings": qs, "todays": todays, "today": today,
        "pair_times": services.PAIR_TIMES})


@teacher_required
def journal_detail(request, pk):
    offering = _offering(request, pk)
    if request.method == "POST":
        action = request.POST.get("action", "save")
        try:
            if action == "save":
                changed, bad = 0, []
                for e in offering.enrollments.select_related("student"):
                    for col in Grade.Column.values:
                        key = f"g-{e.pk}-{col}"
                        if key not in request.POST:
                            continue
                        try:
                            changed += services.set_grade(e, col, request.POST[key].strip(), by=request.user,
                                                          source=_("вручную"), ip=client_ip(request))
                        except StudyError:
                            bad.append(f"{e.student.short_name} ({Grade.Column(col).label})")
                messages.success(request, _("Сохранено. Изменено оценок: %(n)s") % {"n": changed})
                if bad:
                    messages.error(request, _("Не сохранено, нужно число от 0 до 100: %(list)s") % {
                        "list": ", ".join(bad)})
            elif action == "import":
                exam = get_object_or_404(Exam, pk=request.POST.get("exam"), subject=offering.subject)
                if exam.author_id != request.user.id and not request.user.is_admin:
                    raise PermissionDenied
                done, missing = services.import_exam(offering, request.POST.get("column"), exam, by=request.user,
                                                     ip=client_ip(request))
                messages.success(request, _("Из теста перенесено оценок: %(n)s. Без попытки: %(m)s.") % {
                    "n": done, "m": missing})
            elif action == "close":
                n = services.close_offering(offering, by=request.user)
                messages.success(request, _("Ведомость закрыта. Итоги %(n)s студентов ушли в транскрипт.") % {"n": n})
            elif action == "reopen":
                if not request.user.is_admin:
                    raise PermissionDenied
                services.reopen_offering(offering)
                messages.success(request, _("Ведомость снова открыта для правок"))
            elif action == "sync":
                n = services.sync_enrollments(offering)
                messages.success(request, _("Добавлено студентов из групп: %(n)s") % {"n": n})
        except StudyError as exc:
            messages.error(request, str(exc))
        return redirect("academics:journal_detail", pk=offering.pk)
    rows = services.journal(offering)
    exams = Exam.objects.filter(subject=offering.subject)
    if not request.user.is_admin:
        exams = exams.filter(author=request.user)
    return render(request, "academics/journal_detail.html", {
        "offering": offering, "rows": rows, "exams": exams.order_by("-opens_at"),
        "columns": Grade.Column.choices, "pass": services.PASS})


@teacher_required
def journal_history(request, pk):
    offering = _offering(request, pk)
    changes = (GradeChange.objects.filter(enrollment__offering=offering)
               .select_related("enrollment__student", "author")[:300])
    return render(request, "academics/journal_history.html", {"offering": offering, "changes": changes})


@login_required
def grade_sheet(request, pk):
    """Экзаменационная ведомость для печати."""
    offering = get_object_or_404(Offering.objects.select_related("subject", "teacher", "term"), pk=pk)
    if not (services.can_edit(request.user, offering)):
        raise PermissionDenied
    rows = services.journal(offering)
    if request.GET.get("format") == "xlsx":
        return _sheet_xlsx(offering, rows)
    return render(request, "academics/grade_sheet.html", {
        "offering": offering, "rows": rows,
        "groups": ", ".join(offering.groups.values_list("name", flat=True)),
        "control": services.control_label(offering), "now": timezone.now()})


def _sheet_xlsx(offering, rows):
    from exams.xlsx import workbook_response
    data = []
    for i, r in enumerate(rows, start=1):
        mark = r.mark
        exam = _("н/д") if r.admission[0] is False else r.exam
        data.append([i, r.student.full_name, r.student.group, r.rk1, r.rk2, r.rd, exam, r.total,
                     mark[0] if mark else "", float(mark[1]) if mark and mark[1] is not None else None,
                     str(mark[2]) if mark else "", r.attendance_pct])
    return workbook_response(
        f"vedomost_{offering.pk}.xlsx", str(_("Экзаменационная ведомость")),
        [(str(_("Дисциплина")), str(offering.subject)), (str(_("Академический период")), str(offering.term)),
         (str(_("Группы")), ", ".join(offering.groups.values_list("name", flat=True))),
         (str(_("Кредиты ECTS")), offering.credits), (str(_("Форма контроля")), services.control_label(offering)),
         (str(_("Преподаватель")), offering.teacher.full_name),
         (str(_("Ведомость")), str(_("закрыта")) if offering.is_closed else str(_("ведомость не закрыта, итоги предварительные")))],
        ["№", str(_("ФИО студента")), str(_("Группа")), str(_("РК1")), str(_("РК2")), str(_("РД")),
         str(_("Экзамен")), str(_("Итог")), str(_("Буква")), str(_("Баллы")), str(_("Оценка")), str(_("Посещаемость")) + ", %"],
        data, [str(_("Преподаватель")) + " ____________________ " + offering.teacher.short_name,
               str(_("Декан")) + " ____________________"])


# ---------- Занятия и посещаемость ----------

@teacher_required
def lessons(request, pk):
    offering = _offering(request, pk)
    form = LessonForm(request.POST or None, initial={"date": timezone.localdate()})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        lesson = services.open_lesson(offering, d["date"], d["pair"], d["kind"], d["topic"])
        return redirect("academics:lesson", pk=lesson.pk)
    items = offering.lessons.annotate(
        absent=Count("marks", filter=Q(marks__status=Attendance.Status.ABSENT)),
        total=Count("marks"))
    return render(request, "academics/lessons.html", {"offering": offering, "form": form, "lessons": items})


@teacher_required
def lesson(request, pk):
    lesson = get_object_or_404(Lesson.objects.select_related("offering__subject", "offering__term"), pk=pk)
    if not services.can_edit(request.user, lesson.offering):
        raise PermissionDenied
    if request.method == "POST":
        if request.POST.get("action") == "delete":
            offering = lesson.offering
            lesson.delete()
            messages.success(request, _("Занятие удалено"))
            return redirect("academics:lessons", pk=offering.pk)
        statuses = {}
        for key, value in request.POST.items():
            if key.startswith("s-"):
                try:
                    statuses[int(key[2:])] = value
                except ValueError:
                    continue
        lesson.topic = request.POST.get("topic", lesson.topic)[:250]
        lesson.save(update_fields=["topic"])
        services.mark_attendance(lesson, statuses)
        messages.success(request, _("Посещаемость сохранена"))
        return redirect("academics:lesson", pk=lesson.pk)
    marks = {m.student_id: m.status for m in lesson.marks.all()}
    students = [(e.student, marks.get(e.student_id, "p"))
                for e in lesson.offering.enrollments.select_related("student")]
    return render(request, "academics/lesson.html", {
        "lesson": lesson, "students": students, "statuses": Attendance.Status.choices,
        "time": services.PAIR_TIMES.get(lesson.pair)})


@teacher_required
@require_POST
def lesson_from_slot(request, pk):
    """Кнопка «Отметить» у сегодняшнего занятия по расписанию."""
    from .models import ScheduleSlot
    slot = get_object_or_404(ScheduleSlot.objects.select_related("offering"), pk=pk)
    if not services.can_edit(request.user, slot.offering):
        raise PermissionDenied
    lesson = services.open_lesson(slot.offering, timezone.localdate(), slot.pair, slot.kind)
    return redirect("academics:lesson", pk=lesson.pk)


# ---------- Расписание ----------

@login_required
def schedule(request):
    term = Term.current()
    try:
        day = date.fromisoformat(request.GET.get("date", ""))
    except ValueError:
        day = timezone.localdate()
    groups = list(StudyGroup.objects.all())
    group = None
    user = request.user
    if user.is_student:
        slots = services.slots_for(student=user, term=term)
        title = user.group
    elif request.GET.get("group"):
        group = next((g for g in groups if str(g.pk) == request.GET["group"]), None)
        slots = services.slots_for(group=group, term=term) if group else []
        title = group.name if group else ""
    else:
        slots = services.slots_for(teacher=user, term=term)
        title = user.short_name
    days, parity = services.week_grid(list(slots), day, term)
    from datetime import timedelta
    return render(request, "academics/schedule.html", {
        "term": term, "days": days, "parity": parity, "title": title, "groups": groups, "group": group,
        "prev": day - timedelta(days=7), "next": day + timedelta(days=7), "today": timezone.localdate(),
        "pair_times": services.PAIR_TIMES})


# ---------- Студент ----------

@login_required
def my_grades(request):
    term, terms = _term(request)
    enrollments = (Enrollment.objects.filter(student=request.user, offering__term=term)
                   .select_related("offering__subject", "offering__teacher"))
    rows = []
    for e in enrollments:
        row = next((r for r in services.journal(e.offering) if r.enrollment.pk == e.pk), None)
        if row:
            rows.append(row)
    return render(request, "academics/my_grades.html", {
        "term": term, "terms": terms, "rows": rows, "pass": services.PASS,
        "max_absence": int(services.MAX_ABSENCE_SHARE * 100)})


def _student_or_dean(request, pk=None):
    if pk is None:
        return request.user
    if not request.user.is_admin:
        raise PermissionDenied
    return get_object_or_404(User, pk=pk, role=User.Role.STUDENT)


@login_required
def transcript(request, pk=None):
    student = _student_or_dean(request, pk)
    return render(request, "academics/transcript.html", {
        "student": student, "data": services.transcript(student),
        "group": services.student_group(student), "record": services.record_for(student),
        "now": timezone.now()})


@login_required
def study_plan(request):
    return render(request, "academics/study_plan.html", {"plan": services.study_plan(request.user)})


@login_required
def registration(request):
    term = Term.objects.filter(registration_open=True).first() or Term.current()
    if request.method == "POST":
        offering = get_object_or_404(Offering, pk=request.POST.get("offering"))
        try:
            if request.POST.get("action") == "drop":
                services.drop(request.user, offering)
                messages.success(request, _("Вы отказались от дисциплины «%(s)s»") % {"s": offering.subject})
            else:
                services.enroll(request.user, offering)
                messages.success(request, _("Вы записаны на «%(s)s»") % {"s": offering.subject})
        except StudyError as exc:
            messages.error(request, str(exc))
        return redirect("academics:registration")
    return render(request, "academics/registration.html", {
        "term": term, "rows": services.electives(request.user, term),
        "credits": services.term_credits(request.user, term) if term else 0,
        "limit": services.MAX_TERM_CREDITS})


# ---------- Деканат ----------

@admin_required
def dean(request):
    term, terms = _term(request)
    groups = StudyGroup.objects.select_related("program", "curator")
    students = User.objects.filter(role=User.Role.STUDENT, is_active=True)
    statuses = dict(StudentRecord.objects.values_list("status").annotate(n=Count("pk")))
    reports = [services.group_report(g, term) for g in groups]
    return render(request, "academics/dean.html", {
        "term": term, "terms": terms, "reports": reports, "n_students": students.count(),
        "n_without_group": students.exclude(group__in=[g.name for g in groups]).count(),
        "statuses": statuses, "debtors": [r for rep in reports for r in rep["debtors"]],
        "alerts": services.grade_alerts(),
        "offerings": Offering.objects.filter(term=term).select_related("subject", "teacher")
        .annotate(n=Count("enrollments")).order_by("subject__name")})


@admin_required
def dean_group(request, pk):
    term, terms = _term(request)
    group = get_object_or_404(StudyGroup.objects.select_related("program__faculty", "curator"), pk=pk)
    return render(request, "academics/dean_group.html", {
        "report": services.group_report(group, term), "term": term, "terms": terms,
        "course": group.course(term)})


@admin_required
def dean_student(request, pk):
    student = get_object_or_404(User, pk=pk, role=User.Role.STUDENT)
    record = services.record_for(student)
    form = RecordForm(request.POST or None, instance=record)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Карточка студента сохранена"))
        return redirect("academics:dean_student", pk=student.pk)
    term = Term.current()
    current = []
    for e in Enrollment.objects.filter(student=student, offering__term=term).select_related("offering__subject"):
        row = next((r for r in services.journal(e.offering) if r.enrollment.pk == e.pk), None)
        if row:
            current.append(row)
    return render(request, "academics/dean_student.html", {
        "student": student, "form": form, "data": services.transcript(student), "current": current,
        "group": services.student_group(student), "term": term})


def offering_url(o):
    return reverse("academics:journal_detail", args=[o.pk])
