"""Бизнес-логика тестирования. Не зависит от HTTP: её можно вызвать
из веб-интерфейса, из консоли или из тестов (раздел 5.3 пособия)."""
from django.utils.translation import gettext_lazy as _
import random
import secrets
from dataclasses import dataclass
from datetime import timedelta

from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.db.models import Count, ExpressionWrapper, F, FloatField, Q, QuerySet
from django.db.models.functions import Cast
from django.utils import timezone

from .analysis import analyze_items, lint_question, score_summary, similar_pairs
from .dbfuncs import ULower
from .importer import clean_text
from .models import (Attempt, AttemptEvent, AttemptItem, Choice, Exam, KeyCorrection, PracticeAnswer,
                     Question, Retake, Subject, Violation)

GRACE_SECONDS = 5            # запас на сетевую задержку при последнем ответе
VIOLATION_DEBOUNCE_SECONDS = 3
# Нарушением считается только уход со страницы теста. Правую кнопку, копирование
# и горячие клавиши браузер блокирует молча: их легко нажать случайно.
COUNTED_VIOLATIONS = {
    Violation.Kind.TAB_HIDDEN, Violation.Kind.WINDOW_BLUR, Violation.Kind.FULLSCREEN_EXIT,
    Violation.Kind.OTHER_SESSION, Violation.Kind.OFFLINE,
    Violation.Kind.AI_SITE, Violation.Kind.GUARD_LOST,
}
# Записываются и видны преподавателю, но не приближают завершение теста:
# расширение уже заблокировало действие, а само событие ещё не доказывает списывание.
NOTED_EVENTS = {
    Violation.Kind.NEW_TAB, Violation.Kind.AI_EXTENSION, Violation.Kind.GUARD_MISSING,
    Violation.Kind.SITE_BLOCKED,
}
# Заблокированные действия: нарушением не считаются, но видны преподавателю в ленте.
SILENT_BLOCKS = {
    Violation.Kind.COPY, Violation.Kind.PASTE, Violation.Kind.CONTEXT_MENU,
    Violation.Kind.DEVTOOLS, Violation.Kind.PRINT_SCREEN,
}
NOTE_DEBOUNCE_SECONDS = 10
HEARTBEAT_STALE_SECONDS = 45
MIN_CHOICES = 2


class ExamError(Exception):
    """Нарушено правило тестирования. Текст понятен пользователю."""


# ---------- Банк вопросов ----------

BLOCKING_PROBLEMS = (
    _("Пустой текст вопроса"),
    _("Нужно минимум два варианта ответа"),
    _("Должен быть ровно один правильный ответ"),
    _("Отметьте хотя бы один верный ответ"),
    _("Все варианты отмечены верными: так вопрос ничего не проверяет"),
    _("Есть одинаковые варианты ответа"),
)


def validate_question(text: str, choices: list[tuple[str, bool]], multiple: bool = False) -> list[str]:
    """Возвращает предупреждения; бросает ExamError, если вопрос сохранить нельзя."""
    choices = [(t.strip(), ok) for t, ok in choices if t.strip()]
    problems = lint_question(text, choices, multiple=multiple)
    blocking = [p for p in problems if p in BLOCKING_PROBLEMS]
    if blocking:
        raise ExamError("; ".join(str(p) for p in blocking))
    return problems


@transaction.atomic
def save_question(*, subject, author, text: str, choices: list[tuple[str, bool]],
                  topic: str = "", difficulty: int = 2, image: bytes | None = None,
                  question: Question | None = None, exam: Exam | None = None,
                  kind: str = Question.Kind.SINGLE, numeric_answer=None, numeric_tolerance=0,
                  matches: list[str] | None = None) -> tuple[Question, list[str]]:
    """Создаёт или обновляет вопрос вместе с вариантами ответов.
    С `exam` вопрос сразу добавляется в этот тест (и остаётся в банке).

    Для новых типов: NUMBER — числовой ответ и допуск, варианты не нужны; TEXT — варианты это
    принятые ответы; ORDER — варианты в верном порядке; MATCH — варианты это левые части,
    `matches` — правые части пар в том же порядке."""
    text = clean_text(text)
    pairs = None
    if kind == Question.Kind.MATCH:
        pairs = [(clean_text(t), clean_text(m)) for t, m in zip([c[0] for c in choices], matches or [])
                 if (t and t.strip()) or (m and m.strip())]
    choices = [(clean_text(t), ok) for t, ok in choices if t and t.strip()]
    multiple = kind == Question.Kind.MULTIPLE
    if kind in Question.CHOICE_KINDS:
        warnings = validate_question(text, choices, multiple=multiple)
    else:
        warnings = []
        choices, numeric_answer = _validate_special(kind, text, choices, pairs, numeric_answer)
    matches_clean = [m for _t, m in pairs] if pairs else []
    if question is None:
        question = Question(author=author)
    elif question.kind != kind and question.attempt_items.exists():
        raise ExamError(_("Вопрос уже был в тестах: тип вопроса менять нельзя. Создайте новый вопрос"))
    question.kind = kind
    question.numeric_answer = numeric_answer if kind == Question.Kind.NUMBER else None
    question.numeric_tolerance = abs(numeric_tolerance or 0) if kind == Question.Kind.NUMBER else 0
    question.subject, question.text = subject, text
    question.topic, question.difficulty = topic.strip(), difficulty
    if image:
        question.image.save(f"q_{secrets.token_hex(6)}.png", ContentFile(image), save=False)
    question.save()
    used = question.attempt_items.exists()
    if used:
        # Варианты уже попадали студентам — меняем текст, но не ломаем историю ответов.
        existing = list(question.choices.all())
        if len(existing) != len(choices):
            raise ExamError(_("Вопрос уже был в тестах: число вариантов менять нельзя. Создайте новый вопрос"))
        for i, (choice, (t, ok)) in enumerate(zip(existing, choices)):
            choice.text, choice.is_correct = t, ok
            choice.match = matches_clean[i] if i < len(matches_clean) else ""
            choice.position = i
            choice.save()
    else:
        question.choices.all().delete()
        Choice.objects.bulk_create(
            Choice(question=question, text=t, is_correct=ok, position=i,
                   match=matches_clean[i] if i < len(matches_clean) else "")
            for i, (t, ok) in enumerate(choices))
    if exam is not None:
        exam.questions.add(question)
    return question, warnings


def _validate_special(kind, text, choices, pairs, numeric_answer):
    """Проверка вопросов новых типов. Возвращает варианты для сохранения и числовой ответ."""
    from .models import parse_number
    if not text.strip():
        raise ExamError(_("Пустой текст вопроса"))
    if kind == Question.Kind.NUMBER:
        value = numeric_answer if not isinstance(numeric_answer, str) else parse_number(numeric_answer)
        if value is None:
            raise ExamError(_("Укажите верный числовой ответ"))
        return [], value
    if kind == Question.Kind.TEXT:
        if not choices:
            raise ExamError(_("Укажите хотя бы один верный ответ"))
        return [(t, True) for t, _ok in choices], None
    if kind == Question.Kind.ORDER:
        if len(choices) < 3:
            raise ExamError(_("Для вопроса на порядок нужно хотя бы три элемента"))
        if len({t.lower() for t, _ok in choices}) != len(choices):
            raise ExamError(_("Есть одинаковые варианты ответа"))
        return [(t, True) for t, _ok in choices], None
    if kind == Question.Kind.MATCH:
        if not pairs or len(pairs) < 2 or any(not t or not m for t, m in pairs):
            raise ExamError(_("Для соответствия нужно хотя бы две полные пары: левая и правая часть"))
        if len({m.lower() for _t, m in pairs}) != len(pairs) or len({t.lower() for t, _m in pairs}) != len(pairs):
            raise ExamError(_("Есть одинаковые части пар"))
        return [(t, True) for t, _m in pairs], None
    raise ExamError(_("Неизвестный тип вопроса"))


def save_imported(items, *, subject, author, difficulty: int = 2,
                  exam: Exam | None = None) -> tuple[int, list[str]]:
    """Сохраняет вопросы из импорта; возвращает число сохранённых и ошибки."""
    saved, errors = 0, []
    for number, item in enumerate(items, start=1):
        try:
            save_question(subject=subject, author=author, text=item.text,
                          choices=item.choices, topic=item.topic, difficulty=difficulty,
                          image=item.image, exam=exam)
            saved += 1
        except ExamError as exc:
            errors.append(_("Вопрос %(n)s: %(error)s") % {"n": number, "error": exc})
    return saved, errors


def delete_question(question: Question) -> str:
    """Неиспользованный вопрос удаляется, использованный — убирается из банка."""
    if question.attempt_items.exists():
        question.is_active = False
        question.save(update_fields=["is_active"])
        return _("Вопрос уже был в тестах, поэтому он скрыт из банка, а статистика сохранена")
    question.delete()
    return _("Вопрос удалён")


def add_from_bank(exam: Exam, question_ids) -> int:
    """Добавляет в тест вопросы банка той же дисциплины. Возвращает, сколько добавлено."""
    ids = set(Question.objects.filter(id__in=question_ids, subject=exam.subject, is_active=True)
              .exclude(exams=exam).values_list("id", flat=True))
    exam.questions.add(*ids)
    return len(ids)


def remove_from_exam(exam: Exam, question: Question) -> None:
    """Убирает вопрос из теста. Сам вопрос остаётся в банке, а уже выданные
    варианты не меняются."""
    exam.questions.remove(question)


def set_published(exam: Exam, published: bool) -> None:
    if published:
        have = question_pool(exam).count()
        if have < exam.question_count:
            raise ExamError(_("Вопросов в тесте: %(have)s, а в варианте должно быть %(need)s. Добавьте вопросы, потом публикуйте")
                            % {"have": have, "need": exam.question_count})
    exam.is_published = published
    exam.save(update_fields=["is_published"])


def delete_exam(exam: Exam) -> str:
    if exam.attempts.filter(status=Attempt.Status.ACTIVE).exists():
        raise ExamError(_("Тест сейчас пишут. Удалить его можно, когда все закончат"))
    title = exam.title
    exam.delete()
    return _("Тест «%(title)s» удалён вместе с результатами") % {"title": title}


def can_edit_question(user, question: Question) -> bool:
    """Банк общий: брать чужие вопросы в свой тест можно, менять и удалять нельзя."""
    return user.is_admin or question.author_id == user.id


def delete_subject(subject: Subject, user=None) -> str:
    """Дисциплину можно удалить, пока по ней нет тестов. Её вопросы удаляются вместе с ней.
    Если в ней есть вопросы других преподавателей, удалить её может только администратор."""
    if user is not None and not user.is_admin and subject.questions.exclude(author=user).exists():
        raise ExamError(_("В дисциплине «%(name)s» есть вопросы других преподавателей. Удалить её может администратор")
                        % {"name": subject.name})
    n_exams = subject.exams.count()
    if n_exams:
        raise ExamError(_("По дисциплине «%(name)s» есть тесты (%(n)s). Сначала удалите их")
                        % {"name": subject.name, "n": n_exams})
    if AttemptItem.objects.filter(question__subject=subject).exists():
        raise ExamError(_("Вопросы этой дисциплины уже попадали студентам, поэтому её нельзя удалить"))
    name = subject.name
    subject.delete()
    return _("Дисциплина «%(name)s» удалена") % {"name": name}


# ---------- Пересдача ----------

def active_retake(exam: Exam, student, now=None) -> Retake | None:
    now = now or timezone.now()
    return (Retake.objects.filter(exam=exam, student=student, used_at__isnull=True, expires_at__gte=now)
            .order_by("-expires_at").first())


def grant_retake(exam: Exam, student, *, granted_by, expires_at, now=None) -> Retake:
    """Администратор разрешает студенту пройти тест заново до `expires_at`,
    даже если тест уже закрыт. Прошлая попытка останется в истории."""
    now = now or timezone.now()
    if expires_at <= now:
        raise ExamError(_("Срок пересдачи должен быть в будущем"))
    if Attempt.objects.filter(exam=exam, student=student, status=Attempt.Status.ACTIVE).exists():
        raise ExamError(_("Студент сейчас пишет этот тест"))
    Retake.objects.filter(exam=exam, student=student, used_at__isnull=True).delete()
    return Retake.objects.create(exam=exam, student=student, granted_by=granted_by,
                                 created_at=now, expires_at=expires_at)


def cancel_retake(exam: Exam, student) -> None:
    Retake.objects.filter(exam=exam, student=student, used_at__isnull=True).delete()


# ---------- Доступ к тесту ----------

def check_access(exam: Exam, student, *, code: str, ip: str | None, now=None) -> None:
    """Проверяет, может ли студент начать тест. Бросает ExamError."""
    now = now or timezone.now()
    if not exam.is_published:
        raise ExamError(_("Тест ещё не опубликован"))
    # Пересдачу открыл администратор лично для этого студента: сроки и группа не важны.
    if active_retake(exam, student, now) is None:
        if now < exam.opens_at:
            raise ExamError(_("Тест ещё не открыт"))
        if now > exam.closes_at:
            raise ExamError(_("Время для прохождения теста закончилось"))
        groups = exam.group_list
        if groups and (student.group or "").strip().upper() not in groups:
            raise ExamError(_("Этот тест назначен другой группе"))
    if not secrets.compare_digest((code or "").strip().upper(), exam.access_code.strip().upper()):
        raise ExamError(_("Неверный код доступа. Его называет преподаватель в аудитории"))
    prefix = exam.allowed_ip_prefix.strip()
    if prefix and not (ip or "").startswith(prefix):
        raise ExamError(_("Тест можно проходить только с компьютеров учебной аудитории"))


def question_pool(exam: Exam) -> QuerySet:
    """Вопросы, из которых собираются варианты: те, что добавлены в тест."""
    # Вопросам с выбором нужно хотя бы два варианта; числовому ответу варианты не нужны,
    # текстовому достаточно одного принятого ответа.
    return (exam.questions.filter(is_active=True)
            .annotate(n=Count("choices"))
            .filter(Q(n__gte=MIN_CHOICES) | Q(kind=Question.Kind.NUMBER) | Q(kind=Question.Kind.TEXT, n__gte=1)))


# ---------- Случайные варианты ----------

def build_variant(question_ids: list[int], choice_ids: dict[int, list[int]],
                  count: int, seed: int) -> list[tuple[int, list[int]]]:
    """Чистая функция: из банка выбирает `count` вопросов в случайном порядке
    и перемешивает варианты ответов. Одинаковый seed — одинаковый результат."""
    if count <= 0:
        raise ExamError(_("В варианте должен быть хотя бы один вопрос"))
    if len(question_ids) < count:
        raise ExamError(_("Вопросов в тесте: %(have)s, а в варианте нужно %(need)s") % {"have": len(question_ids), "need": count})
    rnd = random.Random(seed)
    picked = rnd.sample(sorted(question_ids), count)
    variant = []
    for qid in picked:
        order = list(choice_ids[qid])
        rnd.shuffle(order)
        variant.append((qid, order))
    return variant


@transaction.atomic
def start_attempt(exam: Exam, student, *, session_key: str, ip: str | None,
                  now=None) -> Attempt:
    """Создаёт попытку с персональным вариантом. Повторно начать нельзя."""
    now = now or timezone.now()
    retake = active_retake(exam, student, now)
    existing = Attempt.objects.filter(exam=exam, student=student).first()
    if existing:
        if retake is None or existing.status == Attempt.Status.ACTIVE:
            return existing
        # Пересдача: прошлая попытка уходит в историю, студент пишет заново.
        existing.archived = True
        existing.save(update_fields=["archived"])
    pool = list(question_pool(exam).values_list("id", flat=True))
    choices: dict[int, list[int]] = {}
    for qid in pool:
        choices[qid] = []
    for qid, cid in (Choice.objects.filter(question_id__in=pool)
                     .exclude(question__kind=Question.Kind.TEXT).values_list("question_id", "id")):
        choices.setdefault(qid, []).append(cid)
    seed = secrets.randbits(48)
    variant = build_variant(pool, choices, exam.question_count, seed)
    # Дедлайн не позже закрытия теста: опоздавший получает меньше времени.
    # При пересдаче тест для студента открыт до срока, который дал администратор.
    closes_at = max(exam.closes_at, retake.expires_at) if retake else exam.closes_at
    # Дополнительное время по особым потребностям: длительность и закрытие сдвигаются на него.
    extra = min(getattr(student, "extra_time_percent", 0) or 0, 300)
    duration = timedelta(minutes=exam.duration_minutes) * (1 + extra / 100)
    if extra:
        closes_at += duration - timedelta(minutes=exam.duration_minutes)
    deadline = min(now + duration, closes_at)
    try:
        attempt = Attempt.objects.create(
            exam=exam, student=student, started_at=now, deadline=deadline, seed=seed,
            session_key=session_key, ip_address=ip, last_seen_at=now, max_score=len(variant),
        )
    except IntegrityError as exc:
        raise ExamError(_("Попытка уже создана")) from exc
    AttemptItem.objects.bulk_create(
        AttemptItem(attempt=attempt, question_id=qid, position=i, choice_order=order)
        for i, (qid, order) in enumerate(variant, start=1)
    )
    if retake:
        Retake.objects.filter(pk=retake.pk).update(used_at=now)
    log_event(attempt, AttemptEvent.Kind.START, now=now)
    return attempt


def log_event(attempt, kind, *, position=None, detail="", correct=None, now=None):
    return AttemptEvent.objects.create(attempt=attempt, kind=kind, position=position,
                                       detail=str(detail or "")[:200], correct=correct,
                                       created_at=now or timezone.now())


def answer_summary(item) -> str:
    """Ответ в виде, понятном преподавателю: номера вариантов так, как их видел студент."""
    kind = item.question.kind
    if kind in (Question.Kind.NUMBER, Question.Kind.TEXT):
        return item.text_answer
    place = {cid: n for n, cid in enumerate(item.choice_order, start=1)}
    if kind == Question.Kind.MATCH:
        return ", ".join(f"{i}→{place.get(c, '—')}" for i, c in enumerate(item.selected_ids or [], start=1)
                         if c is not None)
    return ",".join(str(place[c]) for c in item.picked_ids if c in place)


def log_open(attempt, position: int, now=None) -> None:
    """«Открыл вопрос N»; повторное открытие того же вопроса подряд не пишем."""
    last = attempt.events.order_by("-created_at", "-id").first()
    if last and last.kind == AttemptEvent.Kind.OPEN and last.position == position:
        return
    log_event(attempt, AttemptEvent.Kind.OPEN, position=position, now=now)


# ---------- Ход тестирования ----------

def seconds_left(attempt: Attempt, now=None) -> int:
    now = attempt.paused_at or now or timezone.now()  # на паузе время стоит
    return max(0, int((attempt.deadline - now).total_seconds()))


def ensure_active(attempt: Attempt, now=None) -> None:
    """Если время вышло — закрывает попытку. Бросает ExamError, если она не активна."""
    now = now or timezone.now()
    if attempt.status == Attempt.Status.ACTIVE and attempt.paused_at is None and now > attempt.deadline + timedelta(
            seconds=GRACE_SECONDS):
        finish_attempt(attempt, status=Attempt.Status.EXPIRED, now=now)
    if attempt.status != Attempt.Status.ACTIVE:
        raise ExamError(_("Тест уже завершён"))
    if attempt.paused_at is not None:
        raise ExamError(_("Тест на паузе: нарушений столько, сколько допускает лимит. Подождите решения преподавателя, ответы сохранены, время стоит."))


def ensure_same_session(attempt: Attempt, session_key: str) -> None:
    """Тест идёт только в том браузере, где его начали.
    Если преподаватель разрешил продолжить (ключ сброшен) — браузер закрепляется заново."""
    if not attempt.session_key:
        attempt.session_key = session_key
        attempt.save(update_fields=["session_key"])
        return
    if attempt.session_key != session_key:
        register_violation(attempt, Violation.Kind.OTHER_SESSION)
        raise ExamError(_("Тест уже открыт в другом браузере. Об этом сообщено преподавателю"))


def save_answer(attempt: Attempt, position: int, choice_id, now=None, text: str | None = None) -> AttemptItem:
    """choice_id: номер варианта, None (снять ответ) или список номеров для вопроса
    с несколькими верными ответами, порядка и соответствия. text — для числового
    и текстового ответа."""
    now = now or timezone.now()
    ensure_active(attempt, now)
    try:
        item = attempt.items.select_related("question").get(position=position)
    except AttemptItem.DoesNotExist as exc:
        raise ExamError(_("Такого вопроса нет в вашем варианте")) from exc
    kind = item.question.kind
    had_answer = item.answered_at is not None
    if kind in (Question.Kind.NUMBER, Question.Kind.TEXT):
        value = " ".join(str(text or "").split())[:300]
        if value == item.text_answer:
            return item
        item.text_answer = value
        item.answered_at = now if value else None
        item.save(update_fields=["text_answer", "answered_at"])
        _log_answer(attempt, item, had_answer, now)
        return item
    if kind in (Question.Kind.ORDER, Question.Kind.MATCH):
        ids = choice_id if isinstance(choice_id, list) else []
        ids = [None if i in (None, "") else int(i) for i in ids]
        valid = set(item.choice_order)
        if any(i is not None and i not in valid for i in ids) or len(ids) > len(item.choice_order):
            raise ExamError(_("Такого варианта ответа нет у этого вопроса"))
        if kind == Question.Kind.ORDER and ids and sorted(ids) != sorted(item.choice_order):
            raise ExamError(_("Расставьте все элементы по порядку"))
        item.selected_ids = ids
        item.selected_id = next((i for i in ids if i is not None), None)
        item.answered_at = now if item.selected_id else None
        item.save(update_fields=["selected", "selected_ids", "answered_at"])
        _log_answer(attempt, item, had_answer, now)
        return item
    ids = choice_id if isinstance(choice_id, list) else ([] if choice_id is None else [choice_id])
    ids = [int(i) for i in ids]
    if any(i not in item.choice_order for i in ids):
        raise ExamError(_("Такого варианта ответа нет у этого вопроса"))
    if item.question.kind == Question.Kind.MULTIPLE:
        ids = [i for i in item.choice_order if i in set(ids)]  # порядок как на экране
        item.selected_ids = ids
    elif len(ids) > 1:
        raise ExamError(_("У этого вопроса один верный ответ"))
    else:
        item.selected_ids = []
    item.selected_id = ids[0] if ids else None
    item.answered_at = now if ids else None
    item.save(update_fields=["selected", "selected_ids", "answered_at"])
    _log_answer(attempt, item, had_answer, now)
    return item


def _log_answer(attempt, item, had_answer: bool, now) -> None:
    if item.answered_at is None:
        log_event(attempt, AttemptEvent.Kind.CLEAR, position=item.position, now=now)
        return
    detail = answer_summary(item)
    if had_answer:
        last = (attempt.events.filter(position=item.position, kind__in=(AttemptEvent.Kind.ANSWER, AttemptEvent.Kind.CHANGE))
                .order_by("-created_at", "-id").first())
        if last and last.detail == detail:
            return  # тот же ответ выбран ещё раз
    kind = AttemptEvent.Kind.CHANGE if had_answer else AttemptEvent.Kind.ANSWER
    log_event(attempt, kind, position=item.position, detail=detail, correct=item.is_correct, now=now)


def attempt_item_order(attempt: Attempt, position: int) -> list[int]:
    item = attempt.items.filter(position=position).only("choice_order").first()
    if item is None:
        raise ExamError(_("Такого вопроса нет в вашем варианте"))
    return item.choice_order


def score_items(items) -> int:
    return sum(1 for item in items if item.is_correct)


@transaction.atomic
def finish_attempt(attempt: Attempt, *, status=Attempt.Status.FINISHED, now=None) -> Attempt:
    if attempt.status != Attempt.Status.ACTIVE:
        return attempt
    items = list(attempt.items.select_related("selected", "question").prefetch_related("question__choices"))
    attempt.score = score_items(items)
    attempt.max_score = len(items)
    attempt.status = status
    attempt.finished_at = now or timezone.now()
    attempt.save(update_fields=["score", "max_score", "status", "finished_at"])
    log_event(attempt, AttemptEvent.Kind.FINISH, detail=status, now=attempt.finished_at)
    return attempt


def expire_overdue(attempts=None, now=None) -> int:
    """Закрывает попытки, у которых вышло время, даже если студент закрыл страницу
    и никто не смотрел «Наблюдение». Вызывается перед показом результатов и статистики."""
    now = now or timezone.now()
    qs = (attempts if attempts is not None else Attempt.objects.all()).filter(
        status=Attempt.Status.ACTIVE, paused_at__isnull=True,
        deadline__lt=now - timedelta(seconds=GRACE_SECONDS))
    closed = 0
    for attempt in qs.select_related(None):
        finish_attempt(attempt, status=Attempt.Status.EXPIRED, now=attempt.deadline)
        closed += 1
    return closed


def heartbeat(attempt: Attempt, now=None) -> None:
    Attempt.objects.filter(pk=attempt.pk).update(last_seen_at=now or timezone.now())


def register_violation(attempt: Attempt, kind: str, now=None, detail: str = "") -> bool:
    """Записывает нарушение. Возвращает True, если попытка остановлена.
    Повторы в течение пары секунд (blur + visibilitychange) считаются одним."""
    now = now or timezone.now()
    if kind not in Violation.Kind.values:
        raise ExamError(_("Неизвестный тип нарушения"))
    if attempt.status != Attempt.Status.ACTIVE:
        return attempt.status == Attempt.Status.TERMINATED
    detail = " ".join(str(detail or "").split())[:200]
    if kind in NOTED_EVENTS:
        repeated = attempt.violations.filter(
            kind=kind, detail=detail,
            created_at__gte=now - timedelta(seconds=NOTE_DEBOUNCE_SECONDS)).exists()
        if not repeated:
            Violation.objects.create(attempt=attempt, kind=kind, detail=detail, counted=False,
                                     created_at=now)
        return False
    if kind in SILENT_BLOCKS:
        log_event(attempt, AttemptEvent.Kind.BLOCKED, detail=kind, now=now)
        return False
    if kind not in COUNTED_VIOLATIONS:
        return False
    recent = attempt.violations.filter(
        counted=True, created_at__gte=now - timedelta(seconds=VIOLATION_DEBOUNCE_SECONDS)).exists()
    if not recent:
        Violation.objects.create(attempt=attempt, kind=kind, detail=detail, created_at=now)
        Attempt.objects.filter(pk=attempt.pk).update(violation_count=F("violation_count") + 1)
        attempt.refresh_from_db(fields=["violation_count"])
    limit = attempt.exam.max_violations
    if limit and attempt.violation_count >= limit:
        if attempt.exam.on_violation_limit == Exam.OnLimit.PAUSE:
            if attempt.paused_at is None:
                attempt.paused_at = now
                attempt.save(update_fields=["paused_at"])
                log_event(attempt, AttemptEvent.Kind.PAUSE, now=now)
            return False
        finish_attempt(attempt, status=Attempt.Status.TERMINATED, now=now)
        return True
    return False


def unpause(attempt: Attempt, now=None) -> None:
    """Преподаватель разобрал нарушения и разрешил продолжить: время, простоявшее на паузе,
    возвращается студенту."""
    if attempt.status != Attempt.Status.ACTIVE or attempt.paused_at is None:
        raise ExamError(_("Попытка не на паузе"))
    now = now or timezone.now()
    attempt.deadline += now - attempt.paused_at
    attempt.paused_at = None
    attempt.save(update_fields=["deadline", "paused_at"])
    log_event(attempt, AttemptEvent.Kind.RESUME, now=now)


def allow_resume(attempt: Attempt) -> None:
    """Преподаватель разрешает продолжить тест в другом браузере (например, после сбоя ПК)."""
    if attempt.status != Attempt.Status.ACTIVE:
        raise ExamError(_("Попытка уже завершена"))
    attempt.session_key = ""
    attempt.save(update_fields=["session_key"])


def is_stale(attempt: Attempt, now=None) -> bool:
    """Страница теста давно не выходила на связь (закрыли, выключили сеть)."""
    now = now or timezone.now()
    return (attempt.status == Attempt.Status.ACTIVE and attempt.last_seen_at is not None
            and (now - attempt.last_seen_at).total_seconds() > HEARTBEAT_STALE_SECONDS)


# ---------- Поиск, фильтрация, сортировка ----------

@dataclass(frozen=True)
class SortOption:
    key: str
    label: str
    order_by: tuple[str, ...]


QUESTION_SORTS = {
    s.key: s for s in (
        SortOption("new", _("Сначала новые"), ("-created_at",)),
        SortOption("old", _("Сначала старые"), ("created_at",)),
        SortOption("hard", _("Сначала сложные"), ("-difficulty", "-created_at")),
        SortOption("easy", _("Сначала лёгкие"), ("difficulty", "-created_at")),
        SortOption("used", _("Чаще всего в тестах"), ("-times_used", "-created_at")),
        SortOption("weak", _("Хуже всего решают"), ("solve_rate", "-times_used")),
    )
}

RESULT_SORTS = {
    s.key: s for s in (
        SortOption("score_desc", _("Сначала высокий балл"), ("-score", "student__last_name")),
        SortOption("score_asc", _("Сначала низкий балл"), ("score", "student__last_name")),
        SortOption("name", _("По фамилии"), ("student__last_name", "student__first_name")),
        SortOption("violations", _("Больше нарушений"), ("-violation_count", "student__last_name")),
        SortOption("recent", _("Последние начавшие"), ("-started_at",)),
    )
}


def search_questions(qs: QuerySet, *, text="", subject_id=None, topic="", difficulty=None,
                     sort="new") -> QuerySet:
    """Поиск по тексту вопроса и вариантов, фильтры и сортировка."""
    qs = qs.annotate(
        times_used=Count("attempt_items", distinct=True),
        times_correct=Count("attempt_items", filter=Q(attempt_items__selected__is_correct=True),
                            distinct=True),
    ).annotate(
        solve_rate=ExpressionWrapper(
            Cast("times_correct", FloatField()) / (Cast("times_used", FloatField()) + 0.0001),
            output_field=FloatField()),
    )
    if text:
        needle = text.lower()
        in_choices = (Choice.objects.annotate(t=ULower("text")).filter(t__contains=needle)
                      .values("question_id"))
        qs = qs.annotate(text_l=ULower("text"), topic_l=ULower("topic")).filter(
            Q(text_l__contains=needle) | Q(topic_l__contains=needle) | Q(id__in=in_choices))
    if subject_id:
        qs = qs.filter(subject_id=subject_id)
    if topic:
        qs = qs.annotate(topic_eq=ULower("topic")).filter(topic_eq=topic.lower())
    if difficulty:
        qs = qs.filter(difficulty=difficulty)
    option = QUESTION_SORTS.get(sort, QUESTION_SORTS["new"])
    return qs.order_by(*option.order_by)


def search_results(qs: QuerySet, *, text="", group="", status="", flagged=False,
                   sort="score_desc") -> QuerySet:
    if text:
        needle = text.lower()
        qs = qs.annotate(last_l=ULower("student__last_name"), first_l=ULower("student__first_name"))
        qs = qs.filter(Q(last_l__contains=needle) | Q(first_l__contains=needle)
                       | Q(student__iin__startswith=text))
    if group:
        qs = qs.annotate(group_l=ULower("student__group")).filter(group_l=group.lower())
    if status:
        qs = qs.filter(status=status)
    if flagged:
        qs = qs.filter(violation_count__gt=0)
    option = RESULT_SORTS.get(sort, RESULT_SORTS["score_desc"])
    return qs.order_by(*option.order_by)


# ---------- Анализ результатов теста ----------

FINISHED_STATUSES = (Attempt.Status.FINISHED, Attempt.Status.EXPIRED, Attempt.Status.TERMINATED)


def exam_report(exam: Exam) -> dict:
    expire_overdue(exam.attempts.all())
    """Сводка по тесту: распределение баллов и анализ каждого вопроса."""
    attempts = list(exam.attempts.filter(status__in=FINISHED_STATUSES))
    special = set(Question.objects.filter(attempt_items__attempt__in=attempts)
                  .exclude(kind__in=Question.CHOICE_KINDS).values_list("id", flat=True))
    by_attempt: dict[int, dict] = {a.id: {} for a in attempts}
    if special:
        # Число, текст, порядок, соответствие: в анализ идёт только «верно или нет».
        for item in (AttemptItem.objects.filter(attempt__in=attempts, question_id__in=special)
                     .select_related("question").prefetch_related("question__choices")):
            by_attempt[item.attempt_id][item.question_id] = {"ok": item.is_correct}
    items = AttemptItem.objects.filter(attempt__in=attempts).exclude(question_id__in=special).values_list(
        "attempt_id", "question_id", "selected_id", "selected_ids")
    for attempt_id, qid, cid, cids in items:
        by_attempt[attempt_id][qid] = list(cids) if cids else cid
    answers = [(a.percent, by_attempt[a.id]) for a in attempts]
    qids = {qid for chosen in by_attempt.values() for qid in chosen}
    questions = {
        q.id: {"text": q.text,
               "choices": [(c.id, c.text, c.is_correct) for c in q.choices.all()]}
        for q in Question.objects.filter(id__in=qids).prefetch_related("choices")
    }
    stats = analyze_items(questions, answers)
    stats.sort(key=lambda s: (len(s.flags) == 0, s.p))
    return {"summary": score_summary([a.percent for a in attempts]), "items": stats}



# ---------- Исправление ключа после экзамена ----------

@transaction.atomic
def change_key(question: Question, correct_ids: list[int], *, author, exam: Exam | None = None,
               now=None) -> KeyCorrection:
    """Меняет верный ответ у вопроса и пересчитывает баллы всех завершённых попыток,
    где он был. Запись об исправлении остаётся в журнале."""
    choices = list(question.choices.all())
    valid = {c.id for c in choices}
    correct_ids = [int(i) for i in correct_ids if int(i) in valid]
    if not correct_ids:
        raise ExamError(_("Отметьте верный ответ"))
    if question.kind == Question.Kind.SINGLE and len(correct_ids) != 1:
        raise ExamError(_("У этого вопроса один верный ответ"))
    old = [c.id for c in choices if c.is_correct]
    if set(old) == set(correct_ids):
        raise ExamError(_("Этот ответ уже отмечен верным"))
    for c in choices:
        c.is_correct = c.id in correct_ids
    Choice.objects.bulk_update(choices, ["is_correct"])
    attempts = (Attempt.all_objects.filter(items__question=question, status__in=FINISHED_STATUSES)
                .distinct())
    rescored = changed = 0
    for attempt in attempts:
        items = list(attempt.items.select_related("selected", "question")
                     .prefetch_related("question__choices"))
        score = score_items(items)
        rescored += 1
        if score != attempt.score:
            changed += 1
            Attempt.all_objects.filter(pk=attempt.pk).update(score=score)
    return KeyCorrection.objects.create(
        question=question, exam=exam, author=author, old_correct=old, new_correct=correct_ids,
        attempts_rescored=rescored, scores_changed=changed, created_at=now or timezone.now())


# ---------- Решение преподавателя по нарушению ----------

@transaction.atomic
def decide_violation(violation: Violation, decision: str, *, by, now=None, note: str = "") -> Violation:
    """Подтвердить или снять нарушение. Снятое нарушение не идёт в счётчик попытки."""
    if decision not in (Violation.Decision.CONFIRMED, Violation.Decision.DISMISSED):
        raise ExamError(_("Неизвестное решение"))
    was_dismissed = violation.decision == Violation.Decision.DISMISSED
    violation.decision, violation.decided_by = decision, by
    violation.decided_at = now or timezone.now()
    violation.decision_note = " ".join(str(note or "").split())[:250]
    violation.save(update_fields=["decision", "decided_by", "decided_at", "decision_note"])
    if violation.counted:
        delta = 0
        if decision == Violation.Decision.DISMISSED and not was_dismissed:
            delta = -1
        elif decision == Violation.Decision.CONFIRMED and was_dismissed:
            delta = 1
        if delta:
            attempt = Attempt.all_objects.select_for_update().get(pk=violation.attempt_id)
            attempt.violation_count = max(0, attempt.violation_count + delta)
            attempt.save(update_fields=["violation_count"])
    return violation


# ---------- Тренировка по слабым темам ----------

def practice_topics(student) -> list[dict]:
    """Темы, в которых студент ошибался на тестах и в тренировке, по убыванию ошибок."""
    stats: dict[tuple[int, str], dict] = {}
    items = (AttemptItem.objects.filter(attempt__student=student, attempt__status__in=FINISHED_STATUSES)
             .select_related("question__subject", "selected").prefetch_related("question__choices"))
    for item in items:
        q = item.question
        key = (q.subject_id, q.topic)
        row = stats.setdefault(key, {"subject": q.subject, "topic": q.topic, "total": 0, "wrong": 0})
        row["total"] += 1
        row["wrong"] += 0 if item.is_correct else 1
    # Только дисциплины, где тренировка уже открыта: иначе кнопка вела бы в пустоту.
    open_ids = {s.pk for s in practice_subjects(student)}
    rows = [r for r in stats.values() if r["wrong"] and r["subject"].pk in open_ids]
    for r in rows:
        r["share"] = round(100 * (r["total"] - r["wrong"]) / r["total"])
    return sorted(rows, key=lambda r: (-r["wrong"], r["share"]))


def practice_pool(subject_id: int, now=None) -> QuerySet:
    """Вопросы для тренировки — только из уже закрытых тестов. Вопросы банка, которые
    ещё ни разу не выходили на экзамен, сюда не попадают: иначе студент увидел бы
    вопросы будущих тестов заранее."""
    now = now or timezone.now()
    return (Question.objects.filter(subject_id=subject_id, exams__closes_at__lt=now,
                                    exams__is_published=True, kind__in=Question.CHOICE_KINDS).distinct())


def practice_subjects(student, now=None) -> list[Subject]:
    """Дисциплины, по которым у студента были тесты и есть вопросы для тренировки."""
    now = now or timezone.now()
    ids = (Attempt.all_objects.filter(student=student, status__in=FINISHED_STATUSES)
           .values_list("exam__subject_id", flat=True).distinct())
    return [s for s in Subject.objects.filter(pk__in=list(ids)).order_by("name")
            if practice_pool(s.pk, now).exists()]


def practice_question(student, subject_id: int, topic: str = "", exclude=()) -> Question | None:
    """Следующий вопрос тренировки: из банка дисциплины, сначала из нужной темы,
    без вопросов, на которые студент уже верно ответил в тренировке."""
    solved = PracticeAnswer.objects.filter(student=student, correct=True).values("question_id")
    qs = practice_pool(subject_id).exclude(pk__in=solved).exclude(pk__in=list(exclude))
    if topic:
        in_topic = qs.filter(topic=topic)
        if in_topic.exists():
            qs = in_topic
    ids = list(qs.values_list("pk", flat=True))
    if not ids:
        return None
    return Question.objects.prefetch_related("choices").get(pk=random.choice(ids))


def record_practice(student, question: Question, picked_ids: list[int]) -> PracticeAnswer:
    correct = {c.id for c in question.choices.all() if c.is_correct}
    picked = {int(i) for i in picked_ids}
    return PracticeAnswer.objects.create(student=student, question=question,
                                         picked_ids=sorted(picked), correct=bool(picked) and picked == correct)



def exam_similarity(exam: Exam) -> list[dict]:
    """Пары студентов с совпадающими неверными ответами в этом тесте."""
    attempts = {a.id: a for a in exam.attempts.filter(status__in=FINISHED_STATUSES).select_related("student")}
    answers: dict[int, dict] = {aid: {} for aid in attempts}
    for aid, qid, cid, cids in (AttemptItem.objects.filter(attempt_id__in=attempts,
                                                          question__kind__in=Question.CHOICE_KINDS)
                                .values_list("attempt_id", "question_id", "selected_id", "selected_ids")):
        answers[aid][qid] = list(cids) if cids else cid
    qids = {q for chosen in answers.values() for q in chosen}
    correct: dict[int, set] = {}
    for qid, cid in Choice.objects.filter(question_id__in=qids, is_correct=True).values_list("question_id", "id"):
        correct.setdefault(qid, set()).add(cid)
    pairs = similar_pairs(answers, correct)
    for p in pairs:
        p["first"], p["second"] = attempts[p["a"]], attempts[p["b"]]
    return pairs


# ---------- Апелляции ----------

APPEAL_DAYS = 7  # подать можно в течение недели после закрытия теста


def can_appeal(attempt: Attempt, now=None) -> bool:
    now = now or timezone.now()
    return (attempt.status in FINISHED_STATUSES and attempt.exam.show_review and not attempt.archived
            and now <= attempt.exam.closes_at + timedelta(days=APPEAL_DAYS))


def file_appeal(attempt: Attempt, item_pk: int, text: str, now=None):
    from .models import Appeal
    if not can_appeal(attempt, now):
        raise ExamError(_("Апелляцию по этому тесту подать уже нельзя"))
    text = (text or "").strip()
    if len(text) < 10:
        raise ExamError(_("Опишите, почему вы не согласны: хотя бы одно предложение"))
    item = attempt.items.filter(pk=item_pk).first()
    if item is None:
        raise ExamError(_("Такого вопроса нет в вашем варианте"))
    if Appeal.objects.filter(item=item).exists():
        raise ExamError(_("Апелляция на этот вопрос уже подана"))
    return Appeal.objects.create(item=item, text=text[:1500], created_at=now or timezone.now())


def answer_appeal(appeal, status: str, response: str, *, by, now=None):
    from .models import Appeal
    if status not in (Appeal.Status.ACCEPTED, Appeal.Status.REJECTED):
        raise ExamError(_("Неизвестное решение"))
    response = (response or "").strip()
    if not response:
        raise ExamError(_("Напишите студенту ответ"))
    appeal.status, appeal.response, appeal.answered_by = status, response[:1500], by
    appeal.answered_at = now or timezone.now()
    appeal.save(update_fields=["status", "response", "answered_by", "answered_at"])
    return appeal


def seb_allowed(exam: Exam, request) -> bool:
    """Safe Exam Browser присылает X-SafeExamBrowser-ConfigKeyHash = SHA-256(адрес страницы + Config Key).
    Обычный браузер такой заголовок не посчитает, потому что не знает ключа."""
    import hashlib
    key = (exam.seb_config_key or "").strip()
    if not key:
        return True
    sent = request.headers.get("X-SafeExamBrowser-ConfigKeyHash", "").strip().lower()
    url = request.build_absolute_uri().split("#")[0]
    expected = hashlib.sha256((url + key).encode()).hexdigest()
    return bool(sent) and secrets.compare_digest(sent, expected)


def rhythm_flags(attempt: Attempt) -> list[str]:
    from .analysis import answer_rhythm
    items = attempt.items.select_related("question", "selected").prefetch_related("question__choices")
    answers = [(i.answered_at, i.is_correct) for i in items]
    leaves = list(attempt.violations.filter(kind__in=("tab_hidden", "window_blur", "ai_site"))
                  .values_list("created_at", flat=True))
    return answer_rhythm(answers, leaves)


# ---------- Лента действий для преподавателя ----------

FEED_LIMIT = 80


def _event_text(e) -> tuple[str, str]:
    """Текст строки ленты и её уровень: info, ok, warn, bad."""
    K = AttemptEvent.Kind
    n = e.position
    if e.kind == K.OPEN:
        return _("Открыл вопрос %(n)s") % {"n": n}, "info"
    if e.kind in (K.ANSWER, K.CHANGE):
        what = _answer_words(e)
        base = (_("Ответил на вопрос %(n)s: %(a)s") if e.kind == K.ANSWER
                else _("Изменил ответ на вопрос %(n)s: %(a)s")) % {"n": n, "a": what}
        if e.correct is not None:
            base += " · " + (str(_("верно")) if e.correct else str(_("неверно")))
        return base, "ok" if e.kind == K.ANSWER else "warn"
    if e.kind == K.CLEAR:
        return _("Снял ответ на вопрос %(n)s") % {"n": n}, "info"
    if e.kind == K.RETURN:
        return _("Вернулся на страницу теста через %(s)s с") % {"s": e.detail or "?"}, "warn"
    if e.kind == K.BLOCKED:
        label = dict(Violation.Kind.choices).get(e.detail, e.detail)
        return _("Заблокировано: %(what)s") % {"what": label}, "warn"
    if e.kind == K.FINISH:
        label = dict(Attempt.Status.choices).get(e.detail, "")
        return _("Тест закончен: %(status)s") % {"status": label}, "info"
    if e.kind == K.PAUSE:
        return str(K.PAUSE.label), "bad"
    return str(K(e.kind).label), "info"


def _answer_words(e) -> str:
    detail = e.detail or "—"
    if "→" in detail:
        return _("пары %(p)s") % {"p": detail}
    if detail.replace(",", "").isdigit():
        parts = detail.split(",")
        return (_("вариант %(v)s") if len(parts) == 1 else _("варианты %(v)s")) % {"v": ", ".join(parts)}
    return "«" + detail + "»"


def activity_feed(exam, *, attempt_id=None, since=None, limit=FEED_LIMIT) -> list[dict]:
    """Действия студентов и нарушения одной лентой, новые сверху.
    since — время последней показанной записи: возвращаются только более новые."""
    events = AttemptEvent.objects.filter(attempt__exam=exam, attempt__archived=False).select_related(
        "attempt__student", "attempt__exam")
    violations = Violation.objects.filter(attempt__exam=exam, attempt__archived=False).select_related(
        "attempt__student")
    if attempt_id:
        events = events.filter(attempt_id=attempt_id)
        violations = violations.filter(attempt_id=attempt_id)
    if since is not None:
        events = events.filter(created_at__gt=since)
        violations = violations.filter(created_at__gt=since)
    rows = []
    for e in events.order_by("-created_at", "-id")[:limit]:
        text, level = _event_text(e)
        rows.append({"key": f"e{e.pk}", "at": e.created_at, "attempt": e.attempt_id,
                     "student": e.attempt.student.short_name, "text": str(text), "level": level})
    for v in violations.order_by("-created_at", "-id")[:limit]:
        text = v.get_kind_display() + (f": {v.detail}" if v.detail else "")
        level = "bad" if v.counted and v.decision != Violation.Decision.DISMISSED else "warn"
        rows.append({"key": f"v{v.pk}", "at": v.created_at, "attempt": v.attempt_id,
                     "student": v.attempt.student.short_name, "text": text, "level": level})
    rows.sort(key=lambda r: r["at"], reverse=True)
    return rows[:limit]
