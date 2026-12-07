"""Улучшения из плана развития: пауза вместо автозавершения, доп. время, Excel, апелляции,
новые типы вопросов, номера вариантов вместо id в браузере."""
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from exams import services
from exams.models import Appeal, Attempt, Exam, Question

from .conftest import PASSWORD


def login(client, user):
    assert client.login(iin=user.iin, password=PASSWORD)


def start(exam, student, client=None):
    if client is not None:
        login(client, student)
        client.post(reverse("exams:exam_start", args=[exam.pk]), {"code": exam.access_code})
        return Attempt.objects.get(exam=exam, student=student)
    return services.start_attempt(exam, student, session_key="s", ip="127.0.0.1")


def only(exam, question):
    exam.questions.set([question])
    exam.question_count = 1
    exam.save()


# ---------- Пауза вместо автозавершения ----------

def test_limit_pauses_and_teacher_resumes(client, exam, student, teacher):
    exam.on_violation_limit = Exam.OnLimit.PAUSE
    exam.max_violations = 1
    exam.save()
    attempt = start(exam, student)
    now = timezone.now()
    assert services.register_violation(attempt, "tab_hidden", now=now) is False
    attempt.refresh_from_db()
    assert attempt.status == Attempt.Status.ACTIVE and attempt.paused_at is not None
    item = attempt.items.first()
    with pytest.raises(services.ExamError):
        services.save_answer(attempt, item.position, item.choice_order[0], now=now + timedelta(seconds=5))
    left = services.seconds_left(attempt, now + timedelta(minutes=5))
    assert left == services.seconds_left(attempt, now)      # на паузе время стоит
    services.expire_overdue(now=attempt.deadline + timedelta(hours=1))
    attempt.refresh_from_db()
    assert attempt.status == Attempt.Status.ACTIVE          # просроченной пауза не считается
    deadline = attempt.deadline
    login(client, teacher)
    client.post(reverse("exams:attempt_manage", args=[attempt.pk]), {"action": "unpause"})
    attempt.refresh_from_db()
    assert attempt.paused_at is None and attempt.deadline > deadline


def test_terminate_mode_still_works(exam, student):
    exam.max_violations = 1
    exam.save()
    attempt = start(exam, student)
    assert services.register_violation(attempt, "tab_hidden") is True


def test_new_exam_defaults_to_pause(client, teacher, subject):
    login(client, teacher)
    page = client.get(reverse("exams:exam_new")).content.decode()
    assert 'value="pause"' in page and "checked" in page.split('value="pause"')[1][:40]


def test_violation_note_saved(client, exam, student, teacher):
    attempt = start(exam, student)
    services.register_violation(attempt, "tab_hidden")
    v = attempt.violations.get()
    login(client, teacher)
    client.post(reverse("exams:attempt_manage", args=[attempt.pk]),
                {"action": "dismiss_violation", "violation": v.pk, "note": "Свет моргнул, ПК перезагрузился"})
    v.refresh_from_db()
    assert v.decision_note == "Свет моргнул, ПК перезагрузился"


# ---------- Дополнительное время ----------

def test_extra_time_extends_deadline(exam, student):
    student.extra_time_percent = 50
    student.save()
    exam.duration_minutes = 20
    exam.closes_at = timezone.now() + timedelta(days=1)
    exam.save()
    now = timezone.now()
    attempt = services.start_attempt(exam, student, session_key="s", ip=None, now=now)
    assert attempt.deadline - now == timedelta(minutes=30)


# ---------- Excel ----------

def test_results_and_sheet_xlsx(client, exam, student, teacher):
    services.finish_attempt(start(exam, student))
    login(client, teacher)
    resp = client.get(reverse("exams:exam_results", args=[exam.pk]) + "?export=xlsx")
    assert resp["Content-Type"].startswith("application/vnd.openxmlformats")
    from io import BytesIO
    from openpyxl import load_workbook
    ws = load_workbook(BytesIO(resp.content)).active
    values = [c.value for row in ws.iter_rows() for c in row]
    assert student.full_name in values


def test_xlsx_neutralizes_formulas():
    from exams.xlsx import safe
    assert safe("=HYPERLINK(\"http://x\")").startswith("'")
    assert safe("Иванов") == "Иванов" and safe(5) == 5


# ---------- Апелляции ----------

def test_appeal_flow(client, exam, student, teacher):
    exam.show_review = True
    exam.save()
    attempt = start(exam, student)
    services.finish_attempt(attempt)
    item = attempt.items.first()
    login(client, student)
    client.post(reverse("exams:attempt_appeal", args=[attempt.pk]),
                {"item": item.pk, "text": "Второй вариант тоже верный по учебнику"})
    appeal = Appeal.objects.get()
    resp = client.post(reverse("exams:attempt_appeal", args=[attempt.pk]),
                       {"item": item.pk, "text": "Ещё раз то же самое по этому вопросу"}, follow=True)
    assert Appeal.objects.count() == 1 and "уже подана" in resp.content.decode()
    login(client, teacher)
    assert "Второй вариант тоже верный" in client.get(reverse("exams:exam_appeals", args=[exam.pk])).content.decode()
    client.post(reverse("exams:exam_appeals", args=[exam.pk]),
                {"appeal": appeal.pk, "status": "rejected", "response": "Нет, в учебнике иначе"})
    appeal.refresh_from_db()
    assert appeal.status == "rejected" and appeal.answered_by == teacher
    login(client, student)
    assert "в учебнике иначе" in client.get(reverse("exams:attempt_result", args=[attempt.pk])).content.decode()


def test_appeal_needs_open_review(exam, student):
    attempt = start(exam, student)
    services.finish_attempt(attempt)
    with pytest.raises(services.ExamError):
        services.file_appeal(attempt, attempt.items.first().pk, "Не согласен с ключом ответа")


# ---------- Новые типы вопросов ----------

def test_numeric_question(exam, subject, teacher, student):
    q, _ = services.save_question(subject=subject, author=teacher, text="Сколько будет $\\pi$ до сотых?",
                                  choices=[], kind=Question.Kind.NUMBER, numeric_answer=Decimal("3.14"),
                                  numeric_tolerance=Decimal("0.01"))
    only(exam, q)
    attempt = start(exam, student)
    item = attempt.items.get()
    assert item.choice_order == []
    services.save_answer(attempt, 1, None, text="3,15")
    item.refresh_from_db()
    assert item.is_correct
    services.save_answer(attempt, 1, None, text="3.2")
    item.refresh_from_db()
    assert not item.is_correct


def test_text_question_answers_never_reach_browser(client, exam, subject, teacher, student):
    q, _ = services.save_question(subject=subject, author=teacher, text="Столица Казахстана?",
                                  choices=[("Астана", True), ("Нур-Султан", True)], kind=Question.Kind.TEXT)
    only(exam, q)
    attempt = start(exam, student, client)
    html = client.get(reverse("exams:attempt_take", args=[attempt.pk])).content.decode()
    assert "Астана" not in html and "answer-text" in html
    services.save_answer(attempt, 1, None, text="  астана. ")
    assert attempt.items.get().is_correct


def test_order_question(exam, subject, teacher, student):
    q, _ = services.save_question(subject=subject, author=teacher, text="Расставьте этапы",
                                  choices=[("Анализ", True), ("Проектирование", True), ("Код", True)],
                                  kind=Question.Kind.ORDER)
    only(exam, q)
    attempt = start(exam, student)
    item = attempt.items.get()
    right = [c.id for c in q.choices.order_by("position")]
    services.save_answer(attempt, 1, list(reversed(right)))
    item.refresh_from_db()
    assert not item.is_correct
    services.save_answer(attempt, 1, right)
    item.refresh_from_db()
    assert item.is_correct
    with pytest.raises(services.ExamError):
        services.save_answer(attempt, 1, right[:2])         # нужно расставить все


def test_match_question(exam, subject, teacher, student):
    q, _ = services.save_question(subject=subject, author=teacher, text="Сопоставьте",
                                  choices=[("H2O", True), ("NaCl", True)], kind=Question.Kind.MATCH,
                                  matches=["вода", "соль"])
    only(exam, q)
    attempt = start(exam, student)
    item = attempt.items.get()
    services.save_answer(attempt, 1, list(item.choice_order))
    item.refresh_from_db()
    assert item.is_correct
    services.save_answer(attempt, 1, list(reversed(item.choice_order)))
    item.refresh_from_db()
    assert not item.is_correct
    with pytest.raises(services.ExamError):
        services.save_question(subject=subject, author=teacher, text="Пусто", choices=[("A", True)],
                               kind=Question.Kind.MATCH, matches=[""])


def test_question_form_creates_new_kinds(client, teacher, subject):
    login(client, teacher)
    base = {"subject": subject.pk, "topic": "", "difficulty": 2, "text": "Вопрос"}
    client.post(reverse("exams:question_new"), {**base, "kind": "number", "numeric_answer": "2,5",
                                                 "numeric_tolerance": "0"})
    assert Question.objects.get(kind="number").numeric_answer == Decimal("2.5")
    client.post(reverse("exams:question_new"), {**base, "text": "Пары", "kind": "match",
                                                 "choice_0": "A", "match_0": "1", "choice_1": "B", "match_1": "2"})
    m = Question.objects.get(kind="match")
    assert [c.match for c in m.choices.all()] == ["1", "2"]
    resp = client.post(reverse("exams:question_new"), {**base, "text": "Порядок", "kind": "order",
                                                        "choice_0": "A", "choice_1": "B"})
    assert resp.status_code == 200 and not Question.objects.filter(kind="order").exists()


def test_analysis_and_review_with_new_kinds(client, exam, subject, teacher, student):
    q, _ = services.save_question(subject=subject, author=teacher, text="Корень из 16", choices=[],
                                  kind=Question.Kind.NUMBER, numeric_answer=Decimal("4"))
    only(exam, q)
    exam.show_review = True
    exam.save()
    attempt = start(exam, student)
    services.save_answer(attempt, 1, None, text="4")
    services.finish_attempt(attempt)
    attempt.refresh_from_db()
    assert attempt.score == 1
    report = services.exam_report(exam)
    assert report["items"][0].p == 1.0
    login(client, teacher)
    assert client.get(reverse("exams:exam_analysis", args=[exam.pk])).status_code == 200
    assert client.get(reverse("exams:attempt_detail", args=[attempt.pk])).status_code == 200
    login(client, student)
    assert "Ответ: 4" in client.get(reverse("exams:attempt_result", args=[attempt.pk])).content.decode()


# ---------- Номера мест вместо id вариантов ----------

def test_browser_gets_positions_not_choice_ids(client, exam, student):
    attempt = start(exam, student, client)
    html = client.get(reverse("exams:attempt_take", args=[attempt.pk])).content.decode()
    item = attempt.items.get(position=1)
    for cid in item.choice_order:
        assert f'value="{cid}"' not in html or cid < len(item.choice_order)
    assert 'value="0"' in html
    # Ответ по номеру места сохраняется как нужный вариант.
    resp = client.post(reverse("exams:attempt_answer", args=[attempt.pk]),
                       data=json.dumps({"position": 1, "idx": 2}), content_type="application/json")
    assert resp.status_code == 200
    item.refresh_from_db()
    assert item.selected_id == item.choice_order[2]
    bad = client.post(reverse("exams:attempt_answer", args=[attempt.pk]),
                      data=json.dumps({"position": 1, "idx": 99}), content_type="application/json")
    assert bad.status_code == 409


# ---------- Ритм ответов ----------

def test_answer_rhythm_flags():
    from datetime import datetime
    from exams.analysis import answer_rhythm
    t0 = datetime(2026, 12, 2, 10, 0, 0)
    leaves = [t0, t0 + timedelta(minutes=2)]
    answers = [(t0 + timedelta(seconds=10), True), (t0 + timedelta(minutes=2, seconds=5), True)]
    assert any("сразу после ухода" in f for f in answer_rhythm(answers, leaves))
    burst = [(t0, False)] + [(t0 + timedelta(minutes=5, seconds=10 * i), True) for i in range(3)]
    assert any("После паузы 5 мин" in f for f in answer_rhythm(burst, []))
    calm = [(t0 + timedelta(minutes=i), i % 2 == 0) for i in range(6)]
    assert answer_rhythm(calm, []) == []


# ---------- Safe Exam Browser ----------

def test_seb_required_when_key_set(client, exam, student):
    import hashlib
    exam.seb_config_key = "abc123configkey"
    exam.save()
    login(client, student)
    url = reverse("exams:exam_start", args=[exam.pk])
    assert client.get(url).status_code == 403
    full = "http://testserver" + url
    good = hashlib.sha256((full + exam.seb_config_key).encode()).hexdigest()
    assert client.get(url, HTTP_X_SAFEEXAMBROWSER_CONFIGKEYHASH=good).status_code == 200
    assert client.get(url, HTTP_X_SAFEEXAMBROWSER_CONFIGKEYHASH="0" * 64).status_code == 403


# ---------- Moodle XML ----------

def test_moodle_roundtrip(client, exam, subject, teacher):
    from exams.moodle_xml import export_questions, parse
    services.save_question(subject=subject, author=teacher, text="Сколько $2+2$?", choices=[],
                           kind=Question.Kind.NUMBER, numeric_answer=Decimal("4"), exam=exam)
    services.save_question(subject=subject, author=teacher, text="Пары", choices=[("H2O", True), ("NaCl", True)],
                           kind=Question.Kind.MATCH, matches=["вода", "соль"], exam=exam)
    login(client, teacher)
    resp = client.get(reverse("exams:exam_moodle_export", args=[exam.pk]))
    assert resp.status_code == 200 and b"<quiz>" in resp.content and b'type="numerical"' in resp.content
    parsed = parse(resp.content)
    kinds = sorted(q["kind"] for q in parsed)
    assert "number" in kinds and "match" in kinds and "single" in kinds
    num = next(q for q in parsed if q["kind"] == "number")
    assert num["numeric"] == Decimal("4") and num["text"] == "Сколько $2+2$?"


def test_moodle_import_view(client, teacher, subject):
    xml = """<?xml version="1.0"?><quiz>
      <question type="category"><category><text>$course$/Python/Циклы</text></category></question>
      <question type="multichoice"><questiontext format="html"><text><![CDATA[<p>Что выведет <b>range(2)</b>?</p>]]></text></questiontext>
        <single>true</single>
        <answer fraction="100"><text>0, 1</text></answer><answer fraction="0"><text>1, 2</text></answer></question>
      <question type="shortanswer"><questiontext format="html"><text>Ключевое слово цикла?</text></questiontext>
        <answer fraction="100"><text>for</text></answer></question>
      <question type="essay"><questiontext format="html"><text>Эссе</text></questiontext></question>
    </quiz>""".encode()
    from django.core.files.uploadedfile import SimpleUploadedFile
    login(client, teacher)
    client.post(reverse("exams:question_import"), {"subject": subject.pk, "difficulty": 2,
                                                    "file": SimpleUploadedFile("bank.xml", xml, "text/xml")})
    q = Question.objects.get(kind="single", topic="Циклы")
    assert q.text == "Что выведет range(2)?" and q.choices.get(is_correct=True).text == "0, 1"
    assert Question.objects.filter(kind="text").exists()


def test_moodle_xml_rejects_entities():
    from exams.moodle_xml import MoodleError, parse
    bomb = b'<?xml version="1.0"?><!DOCTYPE q [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;">]><quiz><question type="shortanswer"><questiontext><text>&b;</text></questiontext><answer fraction="100"><text>x</text></answer></question></quiz>'
    try:
        items = parse(bomb)
    except MoodleError:
        return
    assert "aaaaaaaaaa" not in items[0]["text"]          # сущности не раскрываются


# ---------- Кафедры, доступность, карта аудитории ----------

def test_department_head_sees_but_cannot_edit(client, exam, teacher, student):
    from academics.models import Department
    from accounts.models import User
    from .conftest import _iin
    head = User.objects.create_user(_iin("6705015"), PASSWORD, first_name="З", last_name="Заведующий",
                                    role=User.Role.TEACHER)
    services.finish_attempt(start(exam, student))
    login(client, head)
    assert client.get(reverse("exams:exam_results", args=[exam.pk])).status_code == 403
    d = Department.objects.create(name="Кафедра ИС", head=head)
    d.teachers.add(teacher)
    for name in ("exam_results", "exam_analysis", "exam_monitor"):
        assert client.get(reverse(f"exams:{name}", args=[exam.pk])).status_code == 200, name
    assert exam.title in client.get(reverse("exams:exam_list")).content.decode()
    assert client.get(reverse("exams:exam_edit", args=[exam.pk])).status_code == 404
    attempt = Attempt.objects.get(exam=exam, student=student)
    assert client.post(reverse("exams:attempt_manage", args=[attempt.pk]), {"action": "stop"}).status_code == 403


def test_department_setup_page(client, teacher, db):
    from academics.models import Department
    from accounts.models import User
    from .conftest import _iin
    admin = User.objects.create_user(_iin("6601023"), PASSWORD, first_name="А", last_name="Декан",
                                     role=User.Role.ADMIN)
    login(client, admin)
    client.post(reverse("academics:setup_departments"), {"name": "Кафедра математики", "head": teacher.pk,
                                                         "teachers": [teacher.pk]})
    d = Department.objects.get()
    assert d.head == teacher and list(d.teachers.all()) == [teacher]


def test_accessibility_controls_present(client, student):
    page = client.get(reverse("accounts:login")).content.decode()
    assert 'data-a11y="large"' in page and 'data-a11y="contrast"' in page
    login(client, student)
    page = client.get(reverse("dashboard")).content.decode()
    assert 'class="skip-link"' in page and 'id="main"' in page


def test_monitor_has_room_map(client, exam, teacher):
    login(client, teacher)
    page = client.get(reverse("exams:exam_monitor", args=[exam.pk])).content.decode()
    assert 'id="room"' in page and "renderMap" in page


# ---------- Лента действий в реальном времени ----------

def test_activity_feed_shows_what_student_does(client, exam, student, teacher):
    from exams.models import AttemptEvent
    attempt = start(exam, student, client)
    client.get(reverse("exams:attempt_question", args=[attempt.pk, 2]))
    client.get(reverse("exams:attempt_question", args=[attempt.pk, 2]))      # повтор не пишется
    post = lambda url, data: client.post(url, data=json.dumps(data), content_type="application/json")
    post(reverse("exams:attempt_answer", args=[attempt.pk]), {"position": 2, "idx": 0})
    post(reverse("exams:attempt_answer", args=[attempt.pk]), {"position": 2, "idx": 0})  # тот же ответ
    post(reverse("exams:attempt_answer", args=[attempt.pk]), {"position": 2, "idx": 1})
    post(reverse("exams:attempt_event", args=[attempt.pk]), {"kind": "tab_hidden"})
    post(reverse("exams:attempt_event", args=[attempt.pk]), {"kind": "returned", "detail": "14"})
    post(reverse("exams:attempt_event", args=[attempt.pk]), {"kind": "site_blocked", "detail": "google.com"})
    post(reverse("exams:attempt_event", args=[attempt.pk]), {"kind": "copy"})
    kinds = list(attempt.events.values_list("kind", flat=True))
    assert kinds == ["start", "open", "answer", "change", "return", "blocked"]
    login(client, teacher)
    rows = client.get(reverse("exams:exam_monitor_feed", args=[exam.pk])).json()["rows"]
    texts = " | ".join(r["text"] for r in rows)
    for piece in ("Открыл вопрос 2", "Ответил на вопрос 2: вариант 1", "Изменил ответ на вопрос 2: вариант 2",
                  "через 14 с", "google.com", "Заблокировано"):
        assert piece in texts, piece
    # Только новое после последней записи.
    newest = rows[0]["at"]
    again = client.get(reverse("exams:exam_monitor_feed", args=[exam.pk]), {"since": newest}).json()["rows"]
    assert again == []
    # Хронология на странице попытки.
    assert "Изменил ответ на вопрос 2" in client.get(reverse("exams:attempt_detail", args=[attempt.pk])).content.decode()


def test_feed_is_for_exam_staff_only(client, exam, student):
    login(client, student)
    assert client.get(reverse("exams:exam_monitor_feed", args=[exam.pk])).status_code in (302, 403)


def test_feed_filter_by_student(client, exam, student, other_student, teacher):
    a = start(exam, student)
    b = start(exam, other_student)
    services.save_answer(b, 1, b.items.get(position=1).choice_order[0])
    login(client, teacher)
    rows = client.get(reverse("exams:exam_monitor_feed", args=[exam.pk]), {"attempt": a.pk}).json()["rows"]
    assert rows and all(r["attempt"] == a.pk for r in rows)
