"""Учебный процесс: журнал, допуск, итог и GPA, посещаемость, запись, транскрипт, деканат."""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from academics import services
from academics.models import (Attendance, Enrollment, Faculty, GradeChange, Offering, PlanItem, Program,
                              ScheduleSlot, StudyGroup, Term)
from accounts.models import User
from exams import services as exam_services

from .conftest import PASSWORD, _iin


def login(client, user):
    assert client.login(iin=user.iin, password=PASSWORD)


@pytest.fixture
def admin_user(db):
    return User.objects.create_user(_iin("6501013"), PASSWORD, first_name="Админ", last_name="Деканатов",
                                    role=User.Role.ADMIN)


@pytest.fixture
def term(db):
    today = timezone.localdate()
    return Term.objects.create(year_start=today.year, number=1, starts=today - timedelta(days=60),
                               ends=today + timedelta(days=60), registration_open=True)


@pytest.fixture
def group(db):
    faculty = Faculty.objects.create(name="ФИТ")
    program = Program.objects.create(code="6B06101", name="ИС", faculty=faculty)
    return StudyGroup.objects.create(name="ИС-21", program=program, admission_year=timezone.localdate().year - 1)


@pytest.fixture
def offering(term, group, subject, teacher, student):
    o = Offering.objects.create(term=term, subject=subject, teacher=teacher, credits=5)
    o.groups.set([group])
    services.sync_enrollments(o)
    return o


def enrollment(offering, student):
    return Enrollment.objects.get(offering=offering, student=student)


# ---------- Правила ----------

@pytest.mark.parametrize("score,letter,points", [
    (100, "A", "4.00"), (95, "A", "4.00"), (94, "A-", "3.67"), (85, "B+", "3.33"), (79, "B-", "2.67"),
    (65, "C", "2.00"), (50, "D", "1.00"), (49, "FX", "0.00"), (25, "FX", "0.00"), (24, "F", "0.00")])
def test_letter_scale(score, letter, points):
    got_letter, got_points, _word = services.letter_for(score)
    assert (got_letter, got_points) == (letter, Decimal(points))


def test_final_formula_and_failed_exam():
    assert services.final_score(80, 90, 70) == 79          # 85 * 0.6 + 70 * 0.4
    assert services.final_score(80, None, 70) is None
    # Экзамен ниже 50: дисциплина не сдана, даже если итог по формуле выше 50.
    assert services.letter_for(services.final_score(100, 100, 40), exam=40)[0] == "FX"


def test_sync_enrollments_takes_group_students(offering, student, other_student):
    ids = set(offering.enrollments.values_list("student_id", flat=True))
    assert student.pk in ids and other_student.pk not in ids   # other_student в ИС-22
    assert services.sync_enrollments(offering) == 0


def test_set_grade_validates_and_logs(offering, student, teacher):
    e = enrollment(offering, student)
    assert services.set_grade(e, "rk1", "75", by=teacher)
    assert not services.set_grade(e, "rk1", 75, by=teacher)   # без изменений
    services.set_grade(e, "rk1", "", by=teacher)
    assert list(GradeChange.objects.order_by("pk").values_list("old", "new")) == [(None, 75), (75, None)]
    for bad in ("101", "-1", "abc"):
        with pytest.raises(services.StudyError):
            services.set_grade(e, "rk1", bad, by=teacher)


def test_admission_blocks_exam_on_absences(offering, student, teacher):
    e = enrollment(offering, student)
    services.set_grade(e, "rk1", 90, by=teacher)
    services.set_grade(e, "rk2", 90, by=teacher)
    for day in range(5):
        lesson = services.open_lesson(offering, date(2026, 10, 1) + timedelta(days=day), 1, "lecture")
        services.mark_attendance(lesson, {student.pk: "a" if day < 2 else "p"})
    row = services.journal(offering)[0]
    assert row.lessons == 5 and row.absent == 2
    assert row.admission[0] is False                       # 40 % пропусков
    assert row.mark[0] == "F"


def test_import_exam_takes_best_percent(offering, student, teacher, exam):
    attempt = exam_services.start_attempt(exam, student, session_key="s", ip="127.0.0.1")
    for item in attempt.items.select_related("question"):
        right = item.question.choices.get(is_correct=True)
        exam_services.save_answer(attempt, item.position, right.id)
    exam_services.finish_attempt(attempt)
    done, missing = services.import_exam(offering, "rk1", exam, by=teacher)
    assert (done, missing) == (1, 0)
    row = services.journal(offering)[0]
    assert row.rk1 == 100 and row.sources["rk1"] == exam
    # Ручное сохранение той же оценки не стирает пометку «из теста».
    assert not services.set_grade(row.enrollment, "rk1", "100", by=teacher)


def test_close_offering_goes_to_transcript(offering, student, teacher):
    e = enrollment(offering, student)
    with pytest.raises(services.StudyError):
        services.close_offering(offering, by=teacher)      # итога ещё нет
    for col, v in (("rk1", 90), ("rk2", 100), ("exam", 90)):
        services.set_grade(e, col, v, by=teacher)
    services.close_offering(offering, by=teacher)
    e.refresh_from_db()
    assert (e.final_score, e.letter, e.points) == (93, "A-", Decimal("3.67"))
    with pytest.raises(services.StudyError):
        services.set_grade(e, "exam", 50, by=teacher)      # ведомость закрыта
    data = services.transcript(student)
    assert data["gpa"] == Decimal("3.67") and data["credits"] == 5


def test_registration_rules(term, group, subject, teacher, student, other_student):
    elective = Offering.objects.create(term=term, subject=subject, teacher=teacher, component="kv", capacity=1)
    elective.groups.set([group])
    required = Offering.objects.create(term=term, subject=subject, teacher=teacher, credits=5)
    required.groups.set([group])
    with pytest.raises(services.StudyError):
        services.enroll(student, required)                  # обязательные записывает деканат
    services.enroll(student, elective)
    with pytest.raises(services.StudyError):
        services.enroll(student, elective)                  # повторно
    other_student.group = "ИС-21"
    other_student.save()
    with pytest.raises(services.StudyError):
        services.enroll(other_student, elective)            # мест нет
    services.drop(student, elective)
    term.registration_open = False
    term.save()
    with pytest.raises(services.StudyError):
        services.enroll(student, elective)


def test_study_plan_marks_passed(offering, student, teacher, group, subject):
    PlanItem.objects.create(program=group.program, subject=subject, semester=3, credits=5)
    plan = services.study_plan(student)
    assert plan["semesters"][0][1][0]["state"] == "current"
    e = enrollment(offering, student)
    for col in ("rk1", "rk2", "exam"):
        services.set_grade(e, col, 70, by=teacher)
    services.close_offering(offering, by=teacher)
    plan = services.study_plan(student)
    assert plan["semesters"][0][1][0]["state"] == "passed" and plan["done"] == 5


# ---------- Страницы и права ----------

def test_journal_permissions(client, offering, teacher, student, admin_user):
    other = User.objects.create_user(_iin("6802034"), PASSWORD, first_name="Б", last_name="Другой",
                                     role=User.Role.TEACHER)
    url = reverse("academics:journal_detail", args=[offering.pk])
    login(client, other)
    assert client.get(url).status_code == 403
    login(client, student)
    assert client.get(url).status_code == 403
    login(client, admin_user)
    assert client.get(url).status_code == 200


def test_journal_save_reports_bad_cells(client, offering, teacher, student):
    login(client, teacher)
    e = enrollment(offering, student)
    url = reverse("academics:journal_detail", args=[offering.pk])
    resp = client.post(url, {"action": "save", f"g-{e.pk}-rk1": "80", f"g-{e.pk}-rk2": "двести"}, follow=True)
    text = resp.content.decode()
    assert "Изменено оценок: 1" in text and "Не сохранено" in text
    assert services.journal(offering)[0].rk1 == 80


def test_attendance_flow(client, offering, teacher, student):
    login(client, teacher)
    resp = client.post(reverse("academics:lessons", args=[offering.pk]),
                       {"date": "2026-10-05", "pair": "2", "kind": "lecture", "topic": "Циклы"})
    lesson = offering.lessons.get()
    assert resp.status_code == 302 and Attendance.objects.get(lesson=lesson).status == "p"
    client.post(reverse("academics:lesson", args=[lesson.pk]), {f"s-{student.pk}": "a", "topic": "Циклы"})
    assert Attendance.objects.get(lesson=lesson).status == "a"


def test_pages_for_each_role(client, offering, teacher, student, admin_user, group):
    ScheduleSlot.objects.create(offering=offering, weekday=1, pair=2, room="305")
    login(client, student)
    for name in ("academics:schedule", "academics:my_grades", "academics:transcript",
                 "academics:study_plan", "academics:registration"):
        assert client.get(reverse(name)).status_code == 200, name
    assert "305" in client.get(reverse("academics:schedule")).content.decode()
    assert client.get(reverse("academics:dean")).status_code == 403
    assert client.get(reverse("academics:journal")).status_code == 403
    login(client, teacher)
    for name in ("academics:journal", "academics:schedule"):
        assert client.get(reverse(name)).status_code == 200, name
    assert client.get(reverse("academics:grade_sheet", args=[offering.pk])).status_code == 200
    login(client, admin_user)
    assert client.get(reverse("academics:dean")).status_code == 200
    assert client.get(reverse("academics:dean_group", args=[group.pk])).status_code == 200
    resp = client.post(reverse("academics:dean_student", args=[student.pk]),
                       {"status": "leave", "record_book": "001", "funding": "grant", "note": ""})
    assert resp.status_code == 302 and student.record.status == "leave"
    assert client.get(reverse("academics:dean_transcript", args=[student.pk])).status_code == 200


def test_demo_data_is_created_once(db):
    from django.core.management import call_command
    call_command("seed_demo", verbosity=0)
    assert Term.objects.count() == 2
    assert Offering.objects.filter(closed_at__isnull=False).count() == 3
    from academics.demo import ensure_academic_demo
    assert ensure_academic_demo() is False
    student = User.objects.filter(role=User.Role.STUDENT, group="ИС-21").first()
    assert services.transcript(student)["gpa"] is not None


# ---------- Настройка деканатом без администрирования ----------

def test_setup_pages_admin_only(client, teacher, admin_user, term, group, offering):
    urls = [reverse("academics:setup_offerings"), reverse("academics:setup_terms"),
            reverse("academics:setup_programs"), reverse("academics:setup_groups"),
            reverse("academics:setup_group", args=[group.pk]),
            reverse("academics:setup_program", args=[group.program.pk]),
            reverse("academics:setup_offering", args=[offering.pk]),
            reverse("academics:setup_offering_new"), reverse("academics:setup_term", args=[term.pk])]
    login(client, teacher)
    assert all(client.get(u).status_code == 403 for u in urls)
    login(client, admin_user)
    for u in urls:
        assert client.get(u).status_code == 200, u


def test_setup_full_flow(client, admin_user, teacher, student):
    """Деканат с нуля: семестр, факультет, программа, план, группа, студенты, ведомости, расписание."""
    login(client, admin_user)
    today = timezone.localdate()
    client.post(reverse("academics:setup_terms"), {
        "year_start": today.year, "number": 1, "starts": (today - timedelta(days=30)).isoformat(),
        "ends": (today + timedelta(days=60)).isoformat(), "registration_open": "on"})
    term = Term.objects.get()
    client.post(reverse("academics:setup_programs"), {"action": "faculty", "name": "ФИТ"})
    faculty = Faculty.objects.get()
    client.post(reverse("academics:setup_programs"), {
        "action": "program", "code": "6B01", "name": "ИС", "faculty": faculty.pk, "duration_years": 4})
    program = Program.objects.get()
    admission = today.year  # первый курс, осенний семестр: 1 семестр обучения
    client.post(reverse("academics:setup_program", args=[program.pk]), {
        "action": "item", "new_subject": "Дискретная математика", "semester": 1, "credits": 6,
        "component": "ok", "control": "exam"})
    item = PlanItem.objects.get()
    assert item.subject.name == "Дискретная математика" and item.credits == 6
    client.post(reverse("academics:setup_groups"), {
        "name": "ИС-26", "program": program.pk, "admission_year": admission, "study_language": "kk"})
    group = StudyGroup.objects.get(name="ИС-26")
    resp = client.post(reverse("academics:setup_group", args=[group.pk]),
                       {"action": "add", "iins": f"{student.iin}, 000000000000"}, follow=True)
    student.refresh_from_db()
    assert student.group == "ИС-26" and "000000000000" in resp.content.decode()
    client.post(reverse("academics:setup_group", args=[group.pk]), {"action": "plan", f"t-{item.pk}": teacher.pk})
    offering = Offering.objects.get(term=term)
    assert offering.teacher == teacher and offering.credits == 6
    assert offering.enrollments.filter(student=student).exists()
    # Повторное создание не плодит дубли.
    client.post(reverse("academics:setup_group", args=[group.pk]), {"action": "plan", f"t-{item.pk}": teacher.pk})
    assert Offering.objects.count() == 1
    # Переименование группы переносит студентов.
    client.post(reverse("academics:setup_group", args=[group.pk]), {
        "action": "info", "name": "ИС-26А", "program": program.pk, "admission_year": admission,
        "study_language": "kk"})
    student.refresh_from_db()
    assert student.group == "ИС-26А"
    # Расписание.
    client.post(reverse("academics:setup_offering", args=[offering.pk]), {
        "action": "slot", "weekday": 1, "pair": 2, "kind": "lecture", "room": "305", "weeks": "all"})
    assert offering.slots.count() == 1


def test_slot_conflicts_and_force(client, admin_user, term, group, subject, teacher, offering):
    ScheduleSlot.objects.create(offering=offering, weekday=2, pair=3, room="101", weeks="odd")
    other = Offering.objects.create(term=term, subject=subject, teacher=teacher)
    other.groups.set([group])
    login(client, admin_user)
    url = reverse("academics:setup_offering", args=[other.pk])
    data = {"action": "slot", "weekday": 2, "pair": 3, "kind": "lecture", "room": "101", "weeks": "all"}
    resp = client.post(url, data)
    text = resp.content.decode()
    assert resp.status_code == 200 and "Аудитория 101 занята" in text and "У преподавателя" in text
    assert other.slots.count() == 0
    # Чётные и нечётные недели не мешают друг другу.
    client.post(url, {**data, "weeks": "even"})
    assert other.slots.count() == 1
    client.post(url, {**data, "pair": 4, "weeks": "all"})
    client.post(url, {**data, "weeks": "all", "force": "1"})
    assert other.slots.count() == 3


def test_offering_delete_guard(client, admin_user, offering, student, teacher):
    login(client, admin_user)
    services.set_grade(enrollment(offering, student), "rk1", 70, by=teacher)
    client.post(reverse("academics:setup_offering", args=[offering.pk]), {"action": "delete"})
    assert Offering.objects.filter(pk=offering.pk).exists()


def test_term_validation(client, admin_user):
    login(client, admin_user)
    resp = client.post(reverse("academics:setup_terms"), {
        "year_start": 2026, "number": 1, "starts": "2026-12-01", "ends": "2026-09-01"})
    assert resp.status_code == 200 and not Term.objects.exists()


def test_extra_demo_users_are_idempotent(db):
    from django.core.management import call_command
    from exams.management.commands.seed_demo import ensure_extra_users
    call_command("seed_demo", verbosity=0)
    assert User.objects.filter(role=User.Role.TEACHER).count() == 7
    assert User.objects.filter(role=User.Role.STUDENT).count() == 22
    assert ensure_extra_users() == 0
    s = User.objects.get(iin="051221602108")
    assert s.group == "ИС-22" and s.check_password("adal2026")
    assert Enrollment.objects.filter(student=s).exists()


def test_extra_users_join_existing_semester(db):
    """На живом сайте семестр уже есть: новые студенты попадают в ведомости с оценками."""
    from django.core.management import call_command
    from exams.management.commands.seed_demo import ensure_extra_users
    call_command("seed_demo", verbosity=0)
    User.objects.filter(iin__startswith="05").delete()
    assert ensure_extra_users() == 10
    s = User.objects.get(iin="050312502014")
    rows = [r for o in Offering.objects.filter(enrollments__student=s) for r in services.journal(o)
            if r.student.pk == s.pk]
    assert rows and all(r.rk1 is not None for r in rows)
