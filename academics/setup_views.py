"""Деканат настраивает учебный процесс без администрирования Django: семестры, программы
и учебные планы, группы и их студенты, дисциплины семестра и расписание."""
from django.contrib import messages
from django.db.models import Count, ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _

from accounts.models import User

from . import services
from .forms import (AddStudentsForm, DepartmentForm, FacultyForm, GroupForm, OfferingForm, PlanItemForm,
                    ProgramForm, SlotForm, TermForm, teachers)
from .models import Department, Grade, Offering, PlanItem, Program, ScheduleSlot, StudyGroup, Term
from .views import admin_required


def _render(request, template, ctx, tab):
    ctx["setup_tab"] = tab
    return render(request, f"academics/setup/{template}", ctx)


# ---------- Семестры ----------

@admin_required
def terms(request):
    form = TermForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        term = form.save()
        messages.success(request, _("Семестр «%(t)s» создан") % {"t": term})
        return redirect("academics:setup_terms")
    items = Term.objects.annotate(n=Count("offerings"))
    return _render(request, "terms.html", {"form": form, "terms": items, "current": Term.current()}, "terms")


@admin_required
def term_edit(request, pk):
    term = get_object_or_404(Term, pk=pk)
    if request.method == "POST" and request.POST.get("action") == "delete":
        if term.offerings.exists():
            messages.error(request, _("В семестре есть дисциплины, удалить его нельзя"))
            return redirect("academics:setup_term", pk=term.pk)
        term.delete()
        messages.success(request, _("Семестр удалён"))
        return redirect("academics:setup_terms")
    form = TermForm(request.POST or None, instance=term)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Семестр сохранён"))
        return redirect("academics:setup_terms")
    return _render(request, "term_edit.html", {"form": form, "term": term}, "terms")


# ---------- Программы и учебные планы ----------

@admin_required
def programs(request):
    # Свой auto_id: у факультета и программы есть поле name, а id на странице должны быть разными.
    faculty_form = FacultyForm(request.POST if request.POST.get("action") == "faculty" else None,
                               auto_id="faculty_%s")
    program_form = ProgramForm(request.POST if request.POST.get("action") == "program" else None)
    if request.method == "POST":
        form = faculty_form if request.POST.get("action") == "faculty" else program_form
        if form.is_valid():
            obj = form.save()
            messages.success(request, _("Добавлено: %(x)s") % {"x": obj})
            if isinstance(obj, Program):
                return redirect("academics:setup_program", pk=obj.pk)
            return redirect("academics:setup_programs")
    items = Program.objects.select_related("faculty").annotate(
        n_plan=Count("plan", distinct=True), n_groups=Count("groups", distinct=True))
    return _render(request, "programs.html", {
        "programs": items, "faculty_form": faculty_form, "program_form": program_form}, "programs")


@admin_required
def program(request, pk):
    prog = get_object_or_404(Program.objects.select_related("faculty"), pk=pk)
    action = request.POST.get("action")
    if action == "delete_item":
        item = get_object_or_404(PlanItem, pk=request.POST.get("item"), program=prog)
        item.delete()
        messages.success(request, _("Дисциплина убрана из плана"))
        return redirect("academics:setup_program", pk=prog.pk)
    info_form = ProgramForm(request.POST if action == "info" else None, instance=prog)
    item_form = PlanItemForm(request.POST if action == "item" else None, program=prog)
    if action == "info" and info_form.is_valid():
        info_form.save()
        messages.success(request, _("Программа сохранена"))
        return redirect("academics:setup_program", pk=prog.pk)
    if action == "item" and item_form.is_valid():
        item = item_form.save()
        messages.success(request, _("В план добавлено: %(s)s, %(n)s семестр") % {
            "s": item.subject, "n": item.semester})
        return redirect("academics:setup_program", pk=prog.pk)
    semesters: dict[int, list] = {}
    for item in prog.plan.select_related("subject"):
        semesters.setdefault(item.semester, []).append(item)
    plan = [(sem, items, sum(i.credits for i in items)) for sem, items in sorted(semesters.items())]
    return _render(request, "program.html", {
        "program": prog, "info_form": info_form, "item_form": item_form, "plan": plan,
        "total": sum(c for _s, _i, c in plan)}, "programs")


# ---------- Группы ----------

@admin_required
def groups(request):
    form = GroupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        group = form.save()
        messages.success(request, _("Группа %(g)s создана") % {"g": group})
        return redirect("academics:setup_group", pk=group.pk)
    items = list(StudyGroup.objects.select_related("program", "curator"))
    counts = dict(User.objects.filter(role=User.Role.STUDENT, group__in=[g.name for g in items])
                  .values_list("group").annotate(n=Count("pk")))
    for g in items:
        g.n_students = counts.get(g.name, 0)
    orphans = (User.objects.filter(role=User.Role.STUDENT, is_active=True)
               .exclude(group__in=[g.name for g in items]).order_by("group", "last_name"))
    return _render(request, "groups.html", {"form": form, "groups": items, "orphans": orphans[:200],
                                            "n_orphans": orphans.count()}, "groups")


@admin_required
def group(request, pk):
    grp = get_object_or_404(StudyGroup.objects.select_related("program"), pk=pk)
    action = request.POST.get("action")
    term = Term.current()
    old_name = grp.name
    info_form = GroupForm(request.POST if action == "info" else None, instance=grp)
    add_form = AddStudentsForm(request.POST if action == "add" else None)
    if action == "info" and info_form.is_valid():
        info_form.save()
        moved = services.rename_group(grp, old_name)
        messages.success(request, _("Группа сохранена") + (
            _(". Студентов перенесено в новое название: %(n)s") % {"n": moved} if moved else ""))
        return redirect("academics:setup_group", pk=grp.pk)
    if action == "add" and add_form.is_valid():
        moved, missing = services.add_students(grp, add_form.cleaned_data["iins"])
        messages.success(request, _("Добавлено в группу: %(n)s") % {"n": len(moved)})
        if missing:
            messages.error(request, _("Нет студентов с такими ИИН: %(list)s") % {"list": ", ".join(missing)})
        return redirect("academics:setup_group", pk=grp.pk)
    if action == "remove":
        student = get_object_or_404(User, pk=request.POST.get("student"), role=User.Role.STUDENT)
        services.remove_student(grp, student)
        messages.success(request, _("%(s)s больше не в группе") % {"s": student.short_name})
        return redirect("academics:setup_group", pk=grp.pk)
    if action == "plan" and term:
        chosen = {}
        staff = {str(t.pk): t for t in teachers()}
        for key, value in request.POST.items():
            if key.startswith("t-") and value in staff:
                chosen[int(key[2:])] = staff[value]
        n = services.offerings_from_plan(grp, term, chosen)
        messages.success(request, _("Дисциплины семестра готовы. Новых ведомостей: %(n)s") % {"n": n})
        return redirect("academics:setup_group", pk=grp.pk)
    plan_rows = services.plan_for_term(grp, term) if term else []
    return _render(request, "group.html", {
        "group": grp, "info_form": info_form, "add_form": add_form, "students": grp.students(),
        "term": term, "plan_rows": plan_rows, "teachers": teachers(),
        "semester": term.semester_for(grp.admission_year) if term else None}, "groups")


# ---------- Дисциплины семестра и расписание ----------

def _setup_term(request):
    all_terms = list(Term.objects.all())
    pk = request.GET.get("term") or request.POST.get("term")
    term = next((t for t in all_terms if str(t.pk) == str(pk)), None) if pk else None
    return term or Term.current(), all_terms


@admin_required
def offerings(request):
    term, all_terms = _setup_term(request)
    items = (Offering.objects.filter(term=term).select_related("subject", "teacher")
             .prefetch_related("groups", "slots").annotate(n=Count("enrollments", distinct=True))
             .order_by("subject__name")) if term else []
    return _render(request, "offerings.html", {"term": term, "terms": all_terms, "offerings": items}, "offerings")


@admin_required
def offering_new(request):
    term, all_terms = _setup_term(request)
    if term is None:
        messages.error(request, _("Сначала создайте семестр"))
        return redirect("academics:setup_terms")
    form = OfferingForm(request.POST or None, term=term)
    if request.method == "POST" and form.is_valid():
        o = form.save()
        services.sync_enrollments(o)
        messages.success(request, _("Дисциплина добавлена. Теперь задайте расписание."))
        return redirect("academics:setup_offering", pk=o.pk)
    return _render(request, "offering_new.html", {"form": form, "term": term, "terms": all_terms}, "offerings")


@admin_required
def offering(request, pk):
    o = get_object_or_404(Offering.objects.select_related("subject", "teacher", "term"), pk=pk)
    action = request.POST.get("action")
    if action == "delete":
        if Grade.objects.filter(enrollment__offering=o).exists() or o.lessons.exists():
            messages.error(request, _("По дисциплине уже есть оценки или занятия, удалить её нельзя"))
            return redirect("academics:setup_offering", pk=o.pk)
        term_pk = o.term_id
        o.delete()
        messages.success(request, _("Дисциплина удалена из семестра"))
        return redirect(f"{_url('academics:setup_offerings')}?term={term_pk}")
    if action == "delete_slot":
        get_object_or_404(ScheduleSlot, pk=request.POST.get("slot"), offering=o).delete()
        messages.success(request, _("Занятие убрано из расписания"))
        return redirect("academics:setup_offering", pk=o.pk)
    form = OfferingForm(request.POST if action == "info" else None, instance=o, term=o.term)
    slot_form = SlotForm(request.POST if action == "slot" else None)
    if action == "info" and form.is_valid():
        try:
            form.save()
        except ProtectedError:
            messages.error(request, _("Не удалось сохранить"))
        else:
            n = services.sync_enrollments(o)
            messages.success(request, _("Сохранено") + (_(". Новых студентов в ведомости: %(n)s") % {"n": n} if n else ""))
        return redirect("academics:setup_offering", pk=o.pk)
    if action == "slot" and slot_form.is_valid():
        slot = slot_form.save(commit=False)
        slot.offering = o
        problems = services.slot_conflicts(slot)
        if problems and not request.POST.get("force"):
            for p in problems:
                messages.error(request, p)
            return _render(request, "offering.html", {
                "offering": o, "form": form, "slot_form": slot_form, "conflicts": problems,
                "slots": _slots(o)}, "offerings")
        slot.save()
        messages.success(request, _("Занятие добавлено в расписание"))
        return redirect("academics:setup_offering", pk=o.pk)
    return _render(request, "offering.html", {
        "offering": o, "form": form, "slot_form": slot_form, "slots": _slots(o)}, "offerings")


def _slots(o):
    rows = []
    for s in o.slots.all():
        rows.append({"slot": s, "conflicts": services.slot_conflicts(s),
                     "time": services.PAIR_TIMES.get(s.pair)})
    return rows


def _url(name, *args):
    from django.urls import reverse
    return reverse(name, args=args)


# ---------- Кафедры ----------

@admin_required
def departments(request, pk=None):
    dept = get_object_or_404(Department, pk=pk) if pk else None
    if request.method == "POST" and request.POST.get("action") == "delete" and dept:
        dept.delete()
        messages.success(request, _("Кафедра удалена"))
        return redirect("academics:setup_departments")
    form = DepartmentForm(request.POST or None, instance=dept)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(request, _("Кафедра «%(d)s» сохранена") % {"d": saved})
        return redirect("academics:setup_departments")
    items = Department.objects.select_related("faculty", "head").annotate(n=Count("teachers"))
    return _render(request, "departments.html", {"form": form, "dept": dept, "departments": items}, "departments")
