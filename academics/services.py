"""Правила учебного процесса: оценки по кредитной системе, допуск, посещаемость,
запись на дисциплины, транскрипт и отчёты деканата."""
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _l

from exams.models import Attempt

from .models import (Attendance, Control, Enrollment, Grade, GradeChange, Lesson, Offering,
                     ScheduleSlot, StudentRecord, StudyGroup, Term)

PASS = 50                 # минимальный балл за РК, экзамен и рейтинг допуска
FAIL_FX = 25              # от 25 до 49: FX, можно пересдать
MAX_ABSENCE_SHARE = 0.2   # больше 20 % пропусков без причины: нет допуска
MAX_TERM_CREDITS = 36     # предел кредитов в семестре при записи

# Шкала оценок кредитной системы Казахстана: нижняя граница, буква, баллы GPA, традиционная оценка.
SCALE = [
    (95, "A", Decimal("4.00"), _l("Отлично")),
    (90, "A-", Decimal("3.67"), _l("Отлично")),
    (85, "B+", Decimal("3.33"), _l("Хорошо")),
    (80, "B", Decimal("3.00"), _l("Хорошо")),
    (75, "B-", Decimal("2.67"), _l("Хорошо")),
    (70, "C+", Decimal("2.33"), _l("Удовлетворительно")),
    (65, "C", Decimal("2.00"), _l("Удовлетворительно")),
    (60, "C-", Decimal("1.67"), _l("Удовлетворительно")),
    (55, "D+", Decimal("1.33"), _l("Удовлетворительно")),
    (50, "D", Decimal("1.00"), _l("Удовлетворительно")),
    (25, "FX", Decimal("0.00"), _l("Неудовлетворительно")),
    (0, "F", Decimal("0.00"), _l("Неудовлетворительно")),
]

PAIR_TIMES = {1: ("08:30", "09:50"), 2: ("10:00", "11:20"), 3: ("11:30", "12:50"),
              4: ("13:30", "14:50"), 5: ("15:00", "16:20"), 6: ("16:30", "17:50"), 7: ("18:00", "19:20")}


class StudyError(Exception):
    pass


def letter_for(score: int, exam: int | None = None) -> tuple[str, Decimal, str]:
    """Буква, баллы GPA и традиционная оценка. Экзамен ниже 50 не даёт сдать
    дисциплину, даже если итог по формуле выше."""
    if exam is not None and exam < PASS:
        score = min(score, PASS - 1)
    for bound, letter, points, word in SCALE:
        if score >= bound:
            return letter, points, str(word)
    return "F", Decimal("0.00"), str(SCALE[-1][3])


def admission_rating(rk1: int | None, rk2: int | None) -> int | None:
    if rk1 is None or rk2 is None:
        return None
    return round((rk1 + rk2) / 2)


def final_score(rk1, rk2, exam) -> int | None:
    """Итог = 60 % рейтинга допуска + 40 % экзамена."""
    rd = admission_rating(rk1, rk2)
    if rd is None or exam is None:
        return None
    return round(rd * 0.6 + exam * 0.4)


@dataclass
class Row:
    """Строка журнала: всё, что нужно показать по одному студенту."""
    enrollment: Enrollment
    rk1: int | None = None
    rk2: int | None = None
    exam: int | None = None
    sources: dict = field(default_factory=dict)
    lessons: int = 0
    absent: int = 0
    late: int = 0

    @property
    def student(self):
        return self.enrollment.student

    @property
    def rd(self):
        return admission_rating(self.rk1, self.rk2)

    @property
    def absence_share(self) -> float:
        return self.absent / self.lessons if self.lessons else 0.0

    @property
    def attendance_pct(self) -> int | None:
        if not self.lessons:
            return None
        return round(100 * (self.lessons - self.absent) / self.lessons)

    @property
    def admission(self) -> tuple[bool | None, str]:
        """Допуск к экзамену и причина отказа."""
        if self.absence_share > MAX_ABSENCE_SHARE:
            return False, _("пропусков больше 20 %")
        if self.rk1 is not None and self.rk1 < PASS:
            return False, _("РК1 ниже 50")
        if self.rk2 is not None and self.rk2 < PASS:
            return False, _("РК2 ниже 50")
        if self.rd is None:
            return None, ""
        return True, ""

    @property
    def total(self):
        if self.enrollment.final_score is not None:
            return self.enrollment.final_score
        if self.admission[0] is False:
            return None
        return final_score(self.rk1, self.rk2, self.exam)

    @property
    def mark(self):
        """(буква, баллы, слово) или None, пока итога нет."""
        if self.enrollment.letter:
            return self.enrollment.letter, self.enrollment.points, ""
        if self.admission[0] is False and (self.rd is not None or self.enrollment.offering.is_closed):
            return "F", Decimal("0.00"), _("Не допущен")
        if self.total is None:
            return None
        return letter_for(self.total, self.exam)


def journal(offering: Offering) -> list[Row]:
    """Журнал дисциплины одним проходом: оценки и посещаемость всех студентов."""
    enrollments = list(offering.enrollments.select_related("student"))
    for e in enrollments:
        e.offering = offering  # без лишнего запроса на каждую строку
    rows = {e.pk: Row(e) for e in enrollments}
    for g in Grade.objects.filter(enrollment__offering=offering).select_related("exam"):
        row = rows.get(g.enrollment_id)
        if row:
            setattr(row, g.column, g.value)
            if g.exam_id:
                row.sources[g.column] = g.exam
    lessons = offering.lessons.count()
    by_student = {e.student_id: rows[e.pk] for e in enrollments}
    for row in rows.values():
        row.lessons = lessons
    for student_id, status in Attendance.objects.filter(lesson__offering=offering).values_list(
            "student_id", "status"):
        row = by_student.get(student_id)
        if row is None:
            continue
        if status == Attendance.Status.ABSENT:
            row.absent += 1
        elif status == Attendance.Status.LATE:
            row.late += 1
    return [rows[e.pk] for e in enrollments]


def can_edit(user, offering: Offering) -> bool:
    return user.is_admin or offering.teacher_id == user.id


@transaction.atomic
def set_grade(enrollment: Enrollment, column: str, value, *, by, exam=None, source="", ip=None) -> bool:
    """Ставит или стирает оценку. Возвращает True, если что-то изменилось."""
    if enrollment.offering.is_closed:
        raise StudyError(_("Ведомость закрыта: оценки менять нельзя"))
    if column not in Grade.Column.values:
        raise StudyError(_("Неизвестная колонка журнала"))
    if value in ("", None):
        value = None
    else:
        try:
            value = int(value)
        except (TypeError, ValueError) as exc:
            raise StudyError(_("Оценка должна быть числом от 0 до 100")) from exc
        if not 0 <= value <= 100:
            raise StudyError(_("Оценка должна быть числом от 0 до 100"))
    grade = Grade.objects.filter(enrollment=enrollment, column=column).first()
    old = grade.value if grade else None
    if old == value and (exam is None or (grade is not None and grade.exam_id == exam.pk)):
        return False  # та же оценка: источник «из теста» не теряем
    if value is None:
        if grade:
            grade.delete()
    else:
        Grade.objects.update_or_create(
            enrollment=enrollment, column=column,
            defaults={"value": value, "exam": exam, "updated_by": by, "updated_at": timezone.now()})
    if old != value:
        GradeChange.objects.create(enrollment=enrollment, column=column, old=old, new=value,
                                   source=source, author=by, ip=ip)
    return True


def exam_percent(exam, student) -> int | None:
    """Лучший результат студента по тесту в процентах."""
    best = None
    for score, max_score in Attempt.all_objects.filter(
            exam=exam, student=student, status__in=[Attempt.Status.FINISHED, Attempt.Status.EXPIRED]
    ).values_list("score", "max_score"):
        if max_score:
            pct = round(100 * score / max_score)
            best = pct if best is None else max(best, pct)
    return best


def import_exam(offering: Offering, column: str, exam, *, by, ip=None) -> tuple[int, int]:
    """Переносит результаты теста Адала в колонку журнала.
    Возвращает (сколько оценок поставлено, у скольких студентов нет попытки)."""
    if exam.subject_id != offering.subject_id:
        raise StudyError(_("Тест по другой дисциплине"))
    done = missing = 0
    source = _("тест «%(title)s»") % {"title": exam.title}
    for e in offering.enrollments.select_related("student"):
        pct = exam_percent(exam, e.student)
        if pct is None:
            missing += 1
            continue
        if set_grade(e, column, pct, by=by, exam=exam, source=source, ip=ip):
            done += 1
    return done, missing


@transaction.atomic
def close_offering(offering: Offering, *, by, now=None) -> int:
    """Закрывает ведомость: итог, буква и баллы GPA записываются и идут в транскрипт."""
    if offering.is_closed:
        raise StudyError(_("Ведомость уже закрыта"))
    rows = journal(offering)
    unfinished = [r for r in rows if r.mark is None and r.admission[0] is not False]
    if unfinished:
        raise StudyError(_("Не у всех студентов есть итог. Заполните РК1, РК2 и экзамен: %(names)s") % {
            "names": ", ".join(r.student.short_name for r in unfinished[:5])})
    for r in rows:
        letter, points = r.mark[:2] if r.mark else ("F", Decimal("0.00"))
        e = r.enrollment
        e.final_score = r.total if r.total is not None else 0
        e.letter, e.points = letter, points
        e.save(update_fields=["final_score", "letter", "points"])
    offering.closed_at, offering.closed_by = now or timezone.now(), by
    offering.save(update_fields=["closed_at", "closed_by"])
    return len(rows)


@transaction.atomic
def reopen_offering(offering: Offering) -> None:
    offering.enrollments.update(final_score=None, letter="", points=None)
    offering.closed_at, offering.closed_by = None, None
    offering.save(update_fields=["closed_at", "closed_by"])


# ---------- Состав ведомостей ----------

def sync_enrollments(offering: Offering) -> int:
    """Добавляет в ведомость студентов всех групп дисциплины (для обязательных дисциплин)."""
    if offering.is_elective:
        return 0
    from accounts.models import User
    names = list(offering.groups.values_list("name", flat=True))
    students = User.objects.filter(role=User.Role.STUDENT, group__in=names, is_active=True)
    have = set(offering.enrollments.values_list("student_id", flat=True))
    new = [Enrollment(offering=offering, student=s) for s in students if s.pk not in have]
    Enrollment.objects.bulk_create(new)
    return len(new)


def student_group(student) -> StudyGroup | None:
    return StudyGroup.objects.filter(name=student.group).select_related("program").first() if student.group else None


def term_credits(student, term) -> int:
    return sum(Enrollment.objects.filter(student=student, offering__term=term)
               .values_list("offering__credits", flat=True))


def electives(student, term) -> list[dict]:
    """Дисциплины по выбору, доступные группе студента в этом семестре."""
    group = student_group(student)
    if group is None or term is None:
        return []
    mine = set(Enrollment.objects.filter(student=student).values_list("offering_id", flat=True))
    rows = []
    for o in (Offering.objects.filter(term=term, component="kv", groups=group)
              .select_related("subject", "teacher").distinct()):
        taken = o.enrollments.count()
        rows.append({"offering": o, "enrolled": o.pk in mine, "taken": taken,
                     "full": o.capacity is not None and taken >= o.capacity})
    return rows


@transaction.atomic
def enroll(student, offering: Offering) -> Enrollment:
    term = offering.term
    if not term.registration_open:
        raise StudyError(_("Запись на дисциплины сейчас закрыта"))
    if not offering.is_elective:
        raise StudyError(_("На обязательные дисциплины записывает деканат"))
    group = student_group(student)
    if group is None or not offering.groups.filter(pk=group.pk).exists():
        raise StudyError(_("Эта дисциплина не для вашей группы"))
    if Enrollment.objects.filter(student=student, offering=offering).exists():
        raise StudyError(_("Вы уже записаны"))
    offering = Offering.objects.select_for_update().get(pk=offering.pk)
    if offering.capacity is not None and offering.enrollments.count() >= offering.capacity:
        raise StudyError(_("Мест больше нет"))
    if term_credits(student, term) + offering.credits > MAX_TERM_CREDITS:
        raise StudyError(_("В семестре можно набрать не больше %(n)s кредитов") % {"n": MAX_TERM_CREDITS})
    return Enrollment.objects.create(student=student, offering=offering, chosen=True)


def drop(student, offering: Offering) -> None:
    if not offering.term.registration_open:
        raise StudyError(_("Запись на дисциплины сейчас закрыта"))
    e = Enrollment.objects.filter(student=student, offering=offering, chosen=True).first()
    if e is None:
        raise StudyError(_("Вы не записаны на эту дисциплину"))
    if e.grades.exists():
        raise StudyError(_("По дисциплине уже есть оценки, отказаться нельзя"))
    e.delete()


# ---------- Транскрипт и учебный план ----------

def gpa(enrollments) -> Decimal | None:
    credits = points = Decimal(0)
    for e in enrollments:
        if e.points is None:
            continue
        credits += e.offering.credits
        points += e.points * e.offering.credits
    if not credits:
        return None
    return (points / credits).quantize(Decimal("0.01"))


def transcript(student) -> dict:
    closed = list(Enrollment.objects.filter(student=student, offering__closed_at__isnull=False)
                  .select_related("offering__term", "offering__subject")
                  .order_by("offering__term__year_start", "offering__term__number", "offering__subject__name"))
    terms: dict = {}
    for e in closed:
        terms.setdefault(e.offering.term, []).append(e)
    blocks = [{"term": t, "rows": rows, "gpa": gpa(rows),
               "credits": sum(r.offering.credits for r in rows if r.letter not in ("F", "FX"))}
              for t, rows in terms.items()]
    earned = sum(b["credits"] for b in blocks)
    debts = [e for e in closed if e.letter in ("F", "FX")]
    return {"blocks": blocks, "gpa": gpa(closed), "credits": earned, "debts": debts}


def study_plan(student) -> dict | None:
    """Индивидуальный учебный план: дисциплины программы по семестрам и что уже сдано."""
    group = student_group(student)
    if group is None:
        return None
    passed = {e.offering.subject_id: e for e in Enrollment.objects.filter(
        student=student, offering__closed_at__isnull=False).exclude(letter__in=("F", "FX"))
        .select_related("offering")}
    current = set(Enrollment.objects.filter(student=student, offering__closed_at__isnull=True)
                  .values_list("offering__subject_id", flat=True))
    semesters: dict[int, list] = {}
    total = done = 0
    for item in group.program.plan.select_related("subject"):
        e = passed.get(item.subject_id)
        state = "passed" if e else ("current" if item.subject_id in current else "planned")
        semesters.setdefault(item.semester, []).append({"item": item, "state": state, "enrollment": e})
        total += item.credits
        done += item.credits if e else 0
    return {"group": group, "semesters": sorted(semesters.items()), "total": total, "done": done}


# ---------- Расписание и посещаемость ----------

def week_parity(day: date, term: Term) -> str:
    week = (day - term.starts).days // 7 + 1
    return "odd" if week % 2 else "even"


def slots_for(*, student=None, teacher=None, group=None, term=None):
    term = term or Term.current()
    if term is None:
        return ScheduleSlot.objects.none()
    qs = ScheduleSlot.objects.filter(offering__term=term).select_related(
        "offering__subject", "offering__teacher").prefetch_related("offering__groups")
    if teacher is not None:
        qs = qs.filter(offering__teacher=teacher)
    if group is not None:
        qs = qs.filter(offering__groups=group)
    if student is not None:
        qs = qs.filter(Q(offering__enrollments__student=student)).distinct()
    return qs.order_by("weekday", "pair")


def week_grid(slots, day: date, term: Term | None):
    """Неделя по дням: [(дата, [слоты])], учитывая чётность недели."""
    monday = day - timedelta(days=day.weekday())
    parity = week_parity(monday, term) if term else "odd"
    days = []
    for i in range(6):
        d = monday + timedelta(days=i)
        items = [s for s in slots if s.weekday == i + 1 and s.weeks in ("all", parity)]
        days.append((d, items))
    return days, parity


@transaction.atomic
def open_lesson(offering: Offering, day: date, pair: int, kind: str, topic: str = "") -> Lesson:
    """Создаёт занятие и отмечает всех присутствующими: преподавателю остаётся отметить отсутствующих."""
    lesson, created = Lesson.objects.get_or_create(
        offering=offering, date=day, pair=pair, defaults={"kind": kind, "topic": topic})
    if created:
        Attendance.objects.bulk_create([
            Attendance(lesson=lesson, student_id=sid)
            for sid in offering.enrollments.values_list("student_id", flat=True)])
    return lesson


def mark_attendance(lesson: Lesson, statuses: dict[int, str]) -> int:
    valid = set(Attendance.Status.values)
    changed = 0
    enrolled = set(lesson.offering.enrollments.values_list("student_id", flat=True))
    for sid, status in statuses.items():
        if status not in valid or sid not in enrolled:
            continue
        Attendance.objects.update_or_create(lesson=lesson, student_id=sid,
                                                      defaults={"status": status})
        changed += 1
    return changed


# ---------- Деканат ----------

def record_for(student) -> StudentRecord:
    record = StudentRecord.objects.get_or_create(student=student)[0]
    return record


def group_report(group: StudyGroup, term: Term | None) -> dict:
    """Успеваемость группы: средний балл по журналам семестра, должники, пропуски."""
    students = list(group.students())
    offerings = list(Offering.objects.filter(term=term, groups=group).select_related("subject", "teacher")) if term else []
    per_student = {s.pk: {"student": s, "scores": [], "debts": [], "absent": 0, "lessons": 0} for s in students}
    for o in offerings:
        for r in journal(o):
            info = per_student.get(r.student.pk)
            if info is None:
                continue
            current = r.total if r.total is not None else r.rd
            if current is not None:
                info["scores"].append(current)
            mark = r.mark
            if (mark and mark[0] in ("F", "FX")) or r.admission[0] is False:
                info["debts"].append(o.subject.name)
            info["absent"] += r.absent
            info["lessons"] += r.lessons
    rows = []
    for info in per_student.values():
        info["avg"] = round(sum(info["scores"]) / len(info["scores"])) if info["scores"] else None
        info["attendance"] = (round(100 * (info["lessons"] - info["absent"]) / info["lessons"])
                              if info["lessons"] else None)
        info["gpa"] = transcript(info["student"])["gpa"]
        info["record"] = record_for(info["student"])
        rows.append(info)
    avgs = [r["avg"] for r in rows if r["avg"] is not None]
    return {
        "group": group, "offerings": offerings, "rows": rows,
        "avg": round(sum(avgs) / len(avgs)) if avgs else None,
        "excellent": [r for r in rows if r["scores"] and min(r["scores"]) >= 90],
        "debtors": [r for r in rows if r["debts"]],
    }


def control_label(offering: Offering) -> str:
    return str(Control(offering.control).label)


# ---------- Настройка деканатом ----------

def weeks_overlap(a: str, b: str) -> bool:
    return a == "all" or b == "all" or a == b


def slot_conflicts(slot: ScheduleSlot) -> list[str]:
    """Накладки в расписании: тот же преподаватель, аудитория или группа в ту же пару."""
    offering = slot.offering
    others = (ScheduleSlot.objects.filter(offering__term=offering.term, weekday=slot.weekday, pair=slot.pair)
              .exclude(pk=slot.pk).select_related("offering__subject", "offering__teacher")
              .prefetch_related("offering__groups"))
    my_groups = set(offering.groups.values_list("pk", flat=True))
    problems = []
    for other in others:
        if not weeks_overlap(slot.weeks, other.weeks):
            continue
        name = other.offering.subject.name
        if other.offering.teacher_id == offering.teacher_id:
            problems.append(_("У преподавателя в это время уже «%(s)s»") % {"s": name})
        if slot.room and other.room.strip().lower() == slot.room.strip().lower():
            problems.append(_("Аудитория %(r)s занята: «%(s)s»") % {"r": slot.room, "s": name})
        shared = my_groups & {g.pk for g in other.offering.groups.all()}
        if shared and other.offering_id != offering.pk:
            groups = ", ".join(g.name for g in other.offering.groups.all() if g.pk in shared)
            problems.append(_("У группы %(g)s в это время «%(s)s»") % {"g": groups, "s": name})
    return problems


def rename_group(group: StudyGroup, old_name: str) -> int:
    """Студенты привязаны к группе по названию: при переименовании переносим их."""
    from accounts.models import User
    if old_name == group.name:
        return 0
    return User.objects.filter(role=User.Role.STUDENT, group=old_name).update(group=group.name)


def add_students(group: StudyGroup, iins: list[str]) -> tuple[list, list[str]]:
    from accounts.models import User
    found = {u.iin: u for u in User.objects.filter(iin__in=iins, role=User.Role.STUDENT)}
    moved = []
    for iin in iins:
        user = found.get(iin)
        if user and user.group != group.name:
            user.group = group.name
            user.save(update_fields=["group"])
            moved.append(user)
    missing = [i for i in iins if i not in found]
    # Новые студенты сразу попадают в ведомости обязательных дисциплин группы.
    for o in Offering.objects.filter(groups=group, closed_at__isnull=True):
        sync_enrollments(o)
    return moved, missing


def remove_student(group: StudyGroup, student) -> None:
    if student.group == group.name:
        student.group = ""
        student.save(update_fields=["group"])


def plan_for_term(group: StudyGroup, term: Term) -> list[dict]:
    """Дисциплины плана, которые группа изучает в этом семестре, и есть ли уже ведомость."""
    semester = term.semester_for(group.admission_year)
    rows = []
    for item in group.program.plan.filter(semester=semester).select_related("subject"):
        existing = Offering.objects.filter(term=term, subject=item.subject, groups=group).first()
        rows.append({"item": item, "offering": existing})
    return rows


@transaction.atomic
def offerings_from_plan(group: StudyGroup, term: Term, teachers: dict) -> int:
    """Создаёт дисциплины семестра по учебному плану. teachers: {pk строки плана: преподаватель}.
    Если такая дисциплина у другого преподавателя уже есть в семестре, группа добавляется в неё."""
    created = 0
    for row in plan_for_term(group, term):
        item, teacher = row["item"], teachers.get(row["item"].pk)
        if row["offering"] is not None or teacher is None:
            continue
        offering = Offering.objects.filter(term=term, subject=item.subject, teacher=teacher,
                                           closed_at__isnull=True).first()
        if offering is None:
            offering = Offering.objects.create(term=term, subject=item.subject, teacher=teacher,
                                               credits=item.credits, component=item.component,
                                               control=item.control)
            created += 1
        offering.groups.add(group)
        sync_enrollments(offering)
    return created


# ---------- Защита журнала от массовой подмены оценок ----------

ALERT_WINDOW_HOURS = 24
ALERT_MASS_CHANGES = 40     # столько изменений одним человеком за сутки уже необычно
ALERT_MAX_SCORES = 10       # и столько «100» подряд, если это больше половины его правок


def grade_alerts(now=None) -> list[dict]:
    """Подозрительная активность в журналах за последние сутки: массовые правки одним
    пользователем, много «100», правки с нескольких IP или в чужих ведомостях.
    Именно так выглядел взлом Platonus в декабре 2026: у студентов вдруг стояли «100» по всем
    предметам. Здесь деканат видит такое сразу, с автором, адресом и списком правок."""
    from collections import defaultdict
    now = now or timezone.now()
    since = now - timedelta(hours=ALERT_WINDOW_HOURS)
    stats = defaultdict(lambda: {"count": 0, "max": 0, "ips": set(), "foreign": 0, "offerings": set(),
                                 "author": None})
    for c in GradeChange.objects.filter(created_at__gte=since).exclude(source="демо").select_related(
            "author", "enrollment__offering"):
        row = stats[c.author_id]
        row["author"] = c.author
        row["count"] += 1
        row["max"] += 1 if c.new == 100 else 0
        if c.ip:
            row["ips"].add(c.ip)
        row["offerings"].add(c.enrollment.offering_id)
        if c.author is not None and not c.author.is_admin and c.enrollment.offering.teacher_id != c.author_id:
            row["foreign"] += 1
    alerts = []
    for row in stats.values():
        reasons = []
        if row["count"] >= ALERT_MASS_CHANGES:
            reasons.append(_("%(n)s изменений за сутки") % {"n": row["count"]})
        if row["max"] >= ALERT_MAX_SCORES and row["max"] * 2 >= row["count"]:
            reasons.append(_("поставлено «100»: %(n)s") % {"n": row["max"]})
        if row["foreign"]:
            reasons.append(_("правки в чужих ведомостях: %(n)s") % {"n": row["foreign"]})
        if len(row["ips"]) >= 3:
            reasons.append(_("правки с %(n)s разных IP") % {"n": len(row["ips"])})
        if reasons:
            alerts.append({**row, "reasons": reasons, "ips": sorted(row["ips"]),
                           "n_offerings": len(row["offerings"])})
    return sorted(alerts, key=lambda a: -a["count"])
