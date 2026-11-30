"""Демо-данные учебного процесса для демо-групп ИС-21 и ИС-22.
Создаются один раз: при заполнении демо-базы и при холодном старте, если семестров ещё нет."""
import random
from datetime import date, timedelta

from django.db import transaction
from django.utils import timezone

from accounts.models import User
from exams.models import Exam, Subject

from . import services
from .models import (Attendance, Faculty, Lesson, Offering, PlanItem, Program, ScheduleSlot,
                     StudentRecord, StudyGroup, Term)

TEACHER_IIN_PREFIXES = ("6203154", "5811093")


def _terms(today: date) -> tuple[Term, Term]:
    """Текущий и прошлый семестры по календарю: осень с 1 сентября, весна с середины января."""
    if today.month >= 9 or (today.month == 1 and today.day <= 15):
        year = today.year if today.month >= 9 else today.year - 1
        cur = Term.objects.create(year_start=year, number=1, starts=date(year, 9, 1),
                                  ends=date(year + 1, 1, 15), registration_open=True)
        prev = Term.objects.create(year_start=year - 1, number=2, starts=date(year, 1, 16),
                                   ends=date(year, 6, 15))
    else:
        year = today.year - 1
        cur = Term.objects.create(year_start=year, number=2, starts=date(today.year, 1, 16),
                                  ends=date(today.year, 6, 15), registration_open=True)
        prev = Term.objects.create(year_start=year, number=1, starts=date(year, 9, 1),
                                   ends=date(today.year, 1, 15))
    return cur, prev


def _subject(name: str) -> Subject:
    return Subject.objects.get_or_create(name=name)[0]


@transaction.atomic
def ensure_academic_demo(today: date | None = None) -> bool:
    if Term.objects.exists():
        return False
    teachers = [User.objects.filter(iin__startswith=p, role=User.Role.TEACHER).first()
                for p in TEACHER_IIN_PREFIXES]
    if not all(teachers):
        return False
    t1, t2 = teachers
    today = today or timezone.localdate()
    rnd = random.Random(2026)

    faculty = Faculty.objects.create(name="Факультет информационных технологий")
    program = Program.objects.create(code="6B06101", name="Информационные системы", faculty=faculty)
    groups = [StudyGroup.objects.create(name=n, program=program, admission_year=today.year - 2
                                        if today.month >= 9 else today.year - 3,
                                        study_language="kk" if n == "ИС-21" else "ru", curator=t1)
              for n in ("ИС-21", "ИС-22")]
    cur, prev = _terms(today)
    sem_cur = cur.semester_for(groups[0].admission_year)
    sem_prev = prev.semester_for(groups[0].admission_year)

    python, math, physics = (_subject(n) for n in ("Программирование на Python", "Высшая математика", "Физика"))
    algo, english, history = (_subject(n) for n in ("Алгоритмы и структуры данных", "Английский язык",
                                                    "Современная история Казахстана"))
    db, web = _subject("Базы данных"), _subject("Веб-дизайн")
    nets, ml = _subject("Компьютерные сети"), _subject("Машинное обучение")

    plan = [(algo, sem_prev, "ok", "exam"), (english, sem_prev, "ok", "exam"), (history, sem_prev, "ok", "exam"),
            (python, sem_cur, "vk", "exam"), (math, sem_cur, "ok", "exam"), (physics, sem_cur, "ok", "exam"),
            (db, sem_cur, "kv", "exam"), (web, sem_cur, "kv", "credit"),
            (nets, sem_cur + 1, "vk", "exam"), (ml, sem_cur + 1, "kv", "exam")]
    for subj, sem, comp, ctrl in plan:
        PlanItem.objects.create(program=program, subject=subj, semester=sem, credits=5,
                                component=comp, control=ctrl)

    students = list(User.objects.filter(role=User.Role.STUDENT, group__in=["ИС-21", "ИС-22"]).order_by("pk"))
    skill = {s.pk: 55 + rnd.randint(0, 40) for s in students}
    for i, s in enumerate(students, start=1):
        StudentRecord.objects.get_or_create(student=s, defaults={
            "record_book": f"{program.code[-3:]}-{groups[0].admission_year % 100}{i:03d}",
            "funding": "grant" if i % 3 else "paid"})

    def offering(term, subj, teacher, comp="ok", control="exam", capacity=None):
        o = Offering.objects.create(term=term, subject=subj, teacher=teacher, credits=5, component=comp,
                                    control=control, capacity=capacity)
        o.groups.set(groups)
        services.sync_enrollments(o)
        return o

    def score(student, spread=12):
        return max(0, min(100, skill[student.pk] + rnd.randint(-spread, spread)))

    # Прошлый семестр: ведомости закрыты, итоги в транскрипте.
    for subj, teacher in ((algo, t1), (english, t2), (history, t2)):
        o = offering(prev, subj, teacher)
        for e in o.enrollments.select_related("student"):
            for col in ("rk1", "rk2", "exam"):
                services.set_grade(e, col, max(50, score(e.student)), by=teacher, source="демо")
        services.close_offering(o, by=teacher)

    # Текущий семестр.
    o_py = offering(cur, python, t1, comp="vk")
    o_math = offering(cur, math, t1)
    o_phys = offering(cur, physics, t2)
    o_db = offering(cur, db, t2, comp="kv", capacity=12)
    o_web = offering(cur, web, t1, comp="kv", control="credit", capacity=8)
    for s in students[::2]:
        services.enroll(s, o_db)
    for s in students[1::3]:
        services.enroll(s, o_web)

    slots = [(o_py, 1, 2, "lecture", "305"), (o_py, 3, 3, "lab", "Компьютерный класс 2"),
             (o_math, 1, 3, "lecture", "212"), (o_math, 4, 1, "practice", "212"),
             (o_phys, 2, 2, "lecture", "Физ. корпус 104"), (o_phys, 5, 2, "lab", "Физ. корпус 110"),
             (o_db, 2, 4, "lecture", "Компьютерный класс 1"), (o_web, 4, 4, "practice", "Компьютерный класс 2"),
             (o_py, 5, 1, "office", "305")]
    for o, weekday, pair, kind, room in slots:
        ScheduleSlot.objects.create(offering=o, weekday=weekday, pair=pair, kind=kind, room=room)

    # Проведённые занятия за прошедшие недели с посещаемостью.
    first = max(cur.starts, today - timedelta(weeks=8))
    for o, weekday, pair, kind, _room in slots:
        d = first + timedelta(days=(weekday - 1 - first.weekday()) % 7)
        while d < today:
            lesson = Lesson.objects.create(offering=o, date=d, pair=pair, kind=kind)
            marks = []
            for sid in o.enrollments.values_list("student_id", flat=True):
                r = rnd.random()
                status = "p" if r < 0.86 else "l" if r < 0.91 else "e" if r < 0.94 else "a"
                marks.append(Attendance(lesson=lesson, student_id=sid, status=status))
            Attendance.objects.bulk_create(marks)
            d += timedelta(days=7)

    # РК1 везде, РК2 по математике. Для Python РК1 берётся из демо-теста, где он есть.
    py_exam = Exam.objects.filter(subject=python, access_code="ADAL24").first()
    for o in (o_py, o_math, o_phys, o_db, o_web):
        for e in o.enrollments.select_related("student"):
            services.set_grade(e, "rk1", score(e.student), by=o.teacher, source="демо")
            if o is o_math:
                services.set_grade(e, "rk2", score(e.student), by=o.teacher, source="демо")
    if py_exam:
        services.import_exam(o_py, "rk1", py_exam, by=t1)
    return True


def welcome_students(students) -> None:
    """Новые демо-студенты: карточка в деканате, ведомости групп, оценки и посещаемость
    наравне с одногруппниками, чтобы журнал не выглядел пустым."""
    from .models import Enrollment, Grade
    rnd = random.Random(len(students) * 7919)
    for s in students:
        StudentRecord.objects.get_or_create(student=s, defaults={"record_book": f"101-{s.iin[-5:]}"})
    groups = {s.group for s in students}
    for o in Offering.objects.filter(groups__name__in=groups, closed_at__isnull=True).distinct():
        services.sync_enrollments(o)
        columns = set(Grade.objects.filter(enrollment__offering=o).values_list("column", flat=True))
        lessons = list(o.lessons.all())
        for e in Enrollment.objects.filter(offering=o, student__in=students):
            for col in columns:
                services.set_grade(e, col, rnd.randint(55, 96), by=o.teacher, source="демо")
            Attendance.objects.bulk_create(
                [Attendance(lesson=l, student_id=e.student_id, status="p" if rnd.random() < 0.9 else "a")
                 for l in lessons], ignore_conflicts=True)
