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
