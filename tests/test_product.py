"""Новые функции: несколько верных ответов, исправление ключа, решения по нарушениям,
похожие ответы, тренировка."""
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from exams import services
from exams.analysis import similar_pairs
from exams.models import Attempt, KeyCorrection, PracticeAnswer, Question, Violation

from .conftest import PASSWORD


def login(client, user):
    assert client.login(iin=user.iin, password=PASSWORD)


def start(exam, student):
    return services.start_attempt(exam, student, session_key="s", ip="127.0.0.1")


def test_multiple_answer_question_is_all_or_nothing(exam, subject, teacher, student):
    q, _ = services.save_question(subject=subject, author=teacher, text="Какие числа чётные?",
                                  choices=[("2", True), ("3", False), ("4", True), ("5", False)],
                                  kind=Question.Kind.MULTIPLE, exam=exam)
    exam.questions.set([q])
    exam.question_count = 1
    exam.save()
    attempt = start(exam, student)
    item = attempt.items.get()
    ids = {c.text: c.id for c in q.choices.all()}
    services.save_answer(attempt, item.position, [ids["2"]])
    item.refresh_from_db()
    assert not item.is_correct
    services.save_answer(attempt, item.position, [ids["4"], ids["2"]])
    item.refresh_from_db()
    assert item.is_correct and item.selected_id is not None
    services.finish_attempt(attempt)
    attempt.refresh_from_db()
    assert attempt.score == 1
    report = services.exam_report(exam)
    assert report["items"][0].p == 1.0


def test_multiple_answer_needs_a_correct_option(subject, teacher):
    with pytest.raises(services.ExamError):
        services.save_question(subject=subject, author=teacher, text="Пусто",
                               choices=[("а", False), ("б", False)], kind=Question.Kind.MULTIPLE)


def test_single_answer_rejects_several_choices(exam, student):
    attempt = start(exam, student)
    item = attempt.items.first()
    with pytest.raises(services.ExamError):
        services.save_answer(attempt, item.position, item.choice_order[:2])


def test_change_key_rescores_everyone(exam, student, other_student, teacher):
    exam.question_count = exam.questions.count()  # общий вопрос у обоих студентов
    exam.save()
    attempts = [start(exam, s) for s in (student, other_student)]
    common = set(attempts[0].items.values_list("question_id", flat=True)) & set(
        attempts[1].items.values_list("question_id", flat=True))
    question = Question.objects.get(pk=min(common))
    wrong = question.choices.filter(is_correct=False).first()
    for a in attempts:
        pos = a.items.get(question=question).position
        services.save_answer(a, pos, wrong.id)
        services.finish_attempt(a)
    before = [Attempt.objects.get(pk=a.pk).score for a in attempts]
    fix = services.change_key(question, [wrong.id], author=teacher, exam=exam)
    after = [Attempt.objects.get(pk=a.pk).score for a in attempts]
    assert [b + 1 for b in before] == after
    assert fix.attempts_rescored == 2 and fix.scores_changed == 2
    with pytest.raises(services.ExamError):
        services.change_key(question, [wrong.id], author=teacher, exam=exam)


def test_key_fix_view_permissions(client, exam, student, teacher, other_student):
    exam.question_count = exam.questions.count()  # вопрос есть у обоих студентов
    exam.save()
    attempt = start(exam, student)
    services.finish_attempt(attempt)
    services.finish_attempt(start(exam, other_student))
    question = attempt.items.first().question
    wrong = question.choices.filter(is_correct=False).first()
    url = reverse("exams:exam_key_fix", args=[exam.pk, question.pk])
    login(client, student)
    assert client.post(url, {"correct": wrong.id}).status_code == 403
    login(client, teacher)
    resp = client.post(url, {"correct": wrong.id})
    assert resp.status_code == 302
    assert KeyCorrection.objects.filter(question=question).exists()
    page = client.get(reverse("exams:exam_analysis", args=[exam.pk])).content.decode()
    assert "Исправления ключа" in page


def test_dismissed_violation_stops_counting(client, exam, student, teacher):
    attempt = start(exam, student)
    services.register_violation(attempt, "tab_hidden")
    attempt.refresh_from_db()
    assert attempt.violation_count == 1
    v = attempt.violations.get()
    login(client, teacher)
    url = reverse("exams:attempt_manage", args=[attempt.pk])
    client.post(url, {"action": "dismiss_violation", "violation": v.pk})
    attempt.refresh_from_db()
    v.refresh_from_db()
    assert attempt.violation_count == 0 and v.decision == Violation.Decision.DISMISSED
    client.post(url, {"action": "confirm_violation", "violation": v.pk})
    attempt.refresh_from_db()
    assert attempt.violation_count == 1


def test_similar_pairs_ignore_shared_right_answers():
    correct = {q: {q * 10} for q in range(1, 7)}
    same_wrong = {1: 11, 2: 21, 3: 31, 4: 40, 5: 50}
    answers = {
        100: dict(same_wrong),
        101: dict(same_wrong),           # те же три ошибки
        102: {q: q * 10 for q in range(1, 6)},  # всё верно
        103: {1: 12, 2: 22, 3: 32},      # ошибки, но другие
    }
    pairs = similar_pairs(answers, correct)
    assert [(p["a"], p["b"]) for p in pairs] == [(100, 101)]
    assert pairs[0]["same"] == 3


def test_practice_uses_only_closed_exams(client, exam, student, subject):
    attempt = start(exam, student)
    services.finish_attempt(attempt)
    login(client, student)
    assert services.practice_subjects(student) == []        # тест ещё открыт
    assert services.practice_topics(student) == []
    exam.closes_at = timezone.now() - timedelta(minutes=1)
    exam.save()
    assert services.practice_subjects(student) == [subject]
    home = client.get(reverse("exams:practice"))
    assert home.status_code == 200
    play = client.get(reverse("exams:practice_play", args=[subject.pk]))
    assert play.status_code == 200
    q = play.context["question"]
    assert q is not None and exam.questions.filter(pk=q.pk).exists()
    right = q.choices.get(is_correct=True)
    resp = client.post(reverse("exams:practice_play", args=[subject.pk]), {"question": q.pk, "answer": right.id})
    assert resp.context["checked"]["correct"] is True
    assert PracticeAnswer.objects.filter(student=student, correct=True).count() == 1


def test_practice_closed_to_foreign_subject(client, student, subject):
    login(client, student)
    assert client.get(reverse("exams:practice_play", args=[subject.pk])).status_code == 403
