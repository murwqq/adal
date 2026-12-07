"""Модель данных: дисциплина → банк вопросов → тест → попытка → ответы."""
from django.utils.translation import gettext_lazy as _
from django.conf import settings
from django.db import models
from django.utils import timezone


def parse_number(text):
    """«3,14», «−2», «1 000» → Decimal; если это не число, None."""
    from decimal import Decimal, InvalidOperation
    raw = str(text or "").strip().replace("−", "-").replace(" ", "").replace(" ", "").replace(",", ".")
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def normalize_text(text) -> str:
    """Текстовый ответ без учёта регистра, лишних пробелов, точки в конце и «ё»."""
    value = " ".join(str(text or "").split()).lower().replace("ё", "е")
    return value.rstrip(".")


class Subject(models.Model):
    name = models.CharField(_("Название"), max_length=150, unique=True)

    class Meta:
        verbose_name = _("дисциплина")
        verbose_name_plural = _("дисциплины")
        ordering = ["name"]

    def __str__(self):
        return self.name


class Question(models.Model):
    """Вопрос банка. Текст хранится только как простой текст:
    никакого жирного/курсива, поэтому оформление не выдаёт правильный ответ.
    Формулы пишутся в LaTeX между знаками $…$ и рисуются одинаково у всех."""

    class Difficulty(models.IntegerChoices):
        EASY = 1, _("Лёгкий")
        MEDIUM = 2, _("Средний")
        HARD = 3, _("Сложный")

    class Kind(models.TextChoices):
        SINGLE = "single", _("Один верный ответ")
        MULTIPLE = "multiple", _("Несколько верных ответов")
        NUMBER = "number", _("Числовой ответ")
        TEXT = "text", _("Короткий текстовый ответ")
        ORDER = "order", _("Порядок")
        MATCH = "match", _("Соответствие")

    # Типы, где студент выбирает из вариантов (у остальных свой способ ответа).
    CHOICE_KINDS = ("single", "multiple")

    subject = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name="questions",
                                verbose_name=_("Дисциплина"))
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                               related_name="questions", verbose_name=_("Автор"))
    topic = models.CharField(_("Тема"), max_length=150, blank=True)
    kind = models.CharField(_("Тип вопроса"), max_length=10, choices=Kind.choices, default=Kind.SINGLE)
    numeric_answer = models.DecimalField(_("Числовой ответ"), max_digits=20, decimal_places=6, null=True, blank=True)
    numeric_tolerance = models.DecimalField(_("Допуск"), max_digits=20, decimal_places=6, default=0,
                                            help_text=_("Насколько ответ может отличаться, например 0,01"))
    text = models.TextField(_("Текст вопроса"))
    image = models.ImageField(_("Рисунок"), upload_to="questions/", blank=True)
    difficulty = models.PositiveSmallIntegerField(_("Сложность"), choices=Difficulty.choices,
                                                  default=Difficulty.MEDIUM)
    is_active = models.BooleanField(_("В банке"), default=True)
    created_at = models.DateTimeField(_("Создан"), auto_now_add=True)

    class Meta:
        verbose_name = _("вопрос")
        verbose_name_plural = _("вопросы")
        ordering = ["-created_at"]

    def __str__(self):
        return self.text[:80]


class Choice(models.Model):
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="choices")
    text = models.CharField(_("Вариант ответа"), max_length=1000)
    is_correct = models.BooleanField(_("Правильный"), default=False)
    # Для «Соответствия»: правая часть пары. Для «Порядка»: место элемента в верной последовательности.
    match = models.CharField(_("Пара"), max_length=1000, blank=True)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]

    def __str__(self):
        return self.text[:60]


class Exam(models.Model):
    """Тест: свой набор вопросов и правила, по которым из него собирается
    вариант для каждого студента."""

    title = models.CharField(_("Название"), max_length=200)
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="exams",
                                verbose_name=_("Дисциплина"))
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                               related_name="exams")
    topic = models.CharField(_("Только тема"), max_length=150, blank=True,
                             help_text=_("Оставьте пустым, чтобы брать вопросы по всей дисциплине"))
    question_count = models.PositiveSmallIntegerField(_("Вопросов в варианте"), default=20)
    duration_minutes = models.PositiveSmallIntegerField(_("Время, минут"), default=30)
    opens_at = models.DateTimeField(_("Открывается"))
    closes_at = models.DateTimeField(_("Закрывается"))
    groups = models.CharField(_("Группы"), max_length=300, blank=True,
                              help_text=_("Через запятую, например: ИС-21, ИС-22. Если оставить пустым, тест увидят все группы"))
    access_code = models.CharField(_("Код доступа"), max_length=12,
                                   help_text=_("Сообщите код студентам в аудитории перед началом"))
    allowed_ip_prefix = models.CharField(
        _("Разрешённая сеть"), max_length=60, blank=True,
        help_text=_("Начало IP-адресов компьютерного класса, например 10.12.5. Если оставить пустым, тест откроется из любой сети"))
    class OnLimit(models.TextChoices):
        PAUSE = "pause", _("Поставить тест на паузу, решает преподаватель")
        TERMINATE = "terminate", _("Завершить тест автоматически")

    max_violations = models.PositiveSmallIntegerField(
        _("Нарушений до завершения"), default=3,
        help_text=_("Уход со страницы, выход из полноэкранного режима и т. п."))
    on_violation_limit = models.CharField(
        _("Когда нарушений столько, сколько в лимите"), max_length=10, choices=OnLimit.choices,
        default=OnLimit.TERMINATE,
        help_text=_("Пауза безопаснее по закону о персональных данных: автоматическое решение, которое влечёт последствия, принимает человек"))
    show_review = models.BooleanField(_("Показать студенту разбор после теста"), default=False)
    require_guard = models.BooleanField(
        _("Только с расширением Адал Guard"), default=False,
        help_text=_("Пока идёт тест, браузер открывает только Адал, а ИИ-сервисы и новые вкладки заблокированы"))
    seb_config_key = models.CharField(
        _("Ключ конфигурации Safe Exam Browser"), max_length=128, blank=True,
        help_text=_("Если заполнить, тест откроется только в Safe Exam Browser с этой конфигурацией: на компьютере класса не запустить другие программы и сайты. Ключ показывает SEB Config Tool (Config Key)"))
    ai_tutor = models.BooleanField(
        _("ИИ-наставник после закрытия теста"), default=True,
        help_text=_("Наставник разбирает со студентом его ошибки наводящими вопросами и не называет правильный ответ"))
    questions = models.ManyToManyField("Question", related_name="exams", blank=True,
                                       verbose_name=_("Вопросы теста"))
    is_published = models.BooleanField(_("Опубликован"), default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("тест")
        verbose_name_plural = _("тесты")
        ordering = ["-opens_at"]

    def __str__(self):
        return self.title

    @property
    def group_list(self) -> list[str]:
        return [g.strip().upper() for g in self.groups.split(",") if g.strip()]

    def is_open(self, now=None) -> bool:
        now = now or timezone.now()
        return self.is_published and self.opens_at <= now <= self.closes_at


class CurrentAttemptManager(models.Manager):
    """По умолчанию видны только текущие попытки, без заменённых пересдачей."""

    def get_queryset(self):
        return super().get_queryset().filter(archived=False)


class Attempt(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", _("Идёт")
        FINISHED = "finished", _("Завершена")
        EXPIRED = "expired", _("Время вышло")
        TERMINATED = "terminated", _("Остановлена за нарушения")

    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="attempts")
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                related_name="attempts")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    started_at = models.DateTimeField(default=timezone.now)
    deadline = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    score = models.PositiveSmallIntegerField(default=0)
    max_score = models.PositiveSmallIntegerField(default=0)
    seed = models.BigIntegerField()
    session_key = models.CharField(max_length=64, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    violation_count = models.PositiveSmallIntegerField(default=0)
    # Тест на паузе после лимита нарушений: время стоит, решает преподаватель.
    paused_at = models.DateTimeField(null=True, blank=True)
    guard_version = models.CharField(max_length=20, blank=True)
    # Попытка, которую заменила пересдача. Остаётся в истории, но не в результатах.
    archived = models.BooleanField(default=False)

    objects = CurrentAttemptManager()
    all_objects = models.Manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["exam", "student"], condition=models.Q(archived=False),
                                    name="one_current_attempt_per_student"),
        ]
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.student} — {self.exam}"

    @property
    def percent(self) -> int:
        from .analysis import percent
        return percent(self.score, self.max_score)


class AttemptItem(models.Model):
    """Вопрос в варианте конкретного студента: свой порядок вопросов и ответов."""

    attempt = models.ForeignKey(Attempt, on_delete=models.CASCADE, related_name="items")
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="attempt_items")
    position = models.PositiveSmallIntegerField()
    choice_order = models.JSONField(default=list)
    selected = models.ForeignKey(Choice, on_delete=models.SET_NULL, null=True, blank=True)
    # Для вопроса с несколькими верными ответами: все отмеченные варианты.
    # В selected тогда лежит первый из них, чтобы «отвечен» считался одинаково.
    selected_ids = models.JSONField(default=list, blank=True)
    text_answer = models.CharField(max_length=300, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["attempt", "position"], name="unique_item_position"),
        ]

    @property
    def picked_ids(self) -> list[int]:
        if self.selected_ids:
            return list(self.selected_ids)
        return [self.selected_id] if self.selected_id else []

    @property
    def is_correct(self) -> bool:
        kind = self.question.kind
        if kind == Question.Kind.MULTIPLE:
            correct = {c.id for c in self.question.choices.all() if c.is_correct}
            return bool(correct) and set(self.picked_ids) == correct
        if kind == Question.Kind.NUMBER:
            value = parse_number(self.text_answer)
            if value is None or self.question.numeric_answer is None:
                return False
            return abs(value - self.question.numeric_answer) <= (self.question.numeric_tolerance or 0)
        if kind == Question.Kind.TEXT:
            given = normalize_text(self.text_answer)
            return bool(given) and given in {normalize_text(c.text) for c in self.question.choices.all()}
        if kind == Question.Kind.ORDER:
            right = [c.id for c in sorted(self.question.choices.all(), key=lambda c: (c.position, c.id))]
            return bool(right) and list(self.selected_ids or []) == right
        if kind == Question.Kind.MATCH:
            # selected_ids[i] — какую правую часть студент поставил к i-й левой (в порядке choice_order).
            picked = list(self.selected_ids or [])
            return bool(self.choice_order) and picked == list(self.choice_order)
        return bool(self.selected and self.selected.is_correct)


class Violation(models.Model):
    class Kind(models.TextChoices):
        TAB_HIDDEN = "tab_hidden", _("Переключился на другую вкладку или окно")
        WINDOW_BLUR = "window_blur", _("Окно теста потеряло фокус")
        FULLSCREEN_EXIT = "fullscreen_exit", _("Вышел из полноэкранного режима")
        COPY = "copy", _("Пытался скопировать текст")
        PASTE = "paste", _("Пытался вставить текст")
        CONTEXT_MENU = "context_menu", _("Открывал контекстное меню (правая кнопка)")
        DEVTOOLS = "devtools", _("Нажимал клавиши инструментов разработчика")
        PRINT_SCREEN = "print_screen", _("Нажимал Print Screen")
        OTHER_SESSION = "other_session", _("Открыл тест на другом компьютере или в другом браузере")
        OFFLINE = "offline", _("Пропадала связь со страницей теста")
        AI_SITE = "ai_site", _("Пытался открыть ИИ-сервис или сайт с ответами")
        NEW_TAB = "new_tab", _("Пытался открыть новую вкладку или окно")
        AI_EXTENSION = "ai_extension", _("В браузере включены ИИ-расширения")
        GUARD_MISSING = "guard_missing", _("Начал тест без расширения Адал Guard")
        GUARD_LOST = "guard_lost", _("Отключил расширение Адал Guard во время теста")
        SITE_BLOCKED = "site_blocked", _("Пытался открыть другой сайт")

    class Decision(models.TextChoices):
        PENDING = "pending", _("Не рассмотрено")
        CONFIRMED = "confirmed", _("Подтверждено")
        DISMISSED = "dismissed", _("Снято преподавателем")

    attempt = models.ForeignKey(Attempt, on_delete=models.CASCADE, related_name="violations")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    detail = models.CharField(max_length=200, blank=True)
    counted = models.BooleanField(default=True)
    decision = models.CharField(max_length=10, choices=Decision.choices, default=Decision.PENDING)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                                   blank=True, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(_("Комментарий преподавателя"), max_length=250, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class Retake(models.Model):
    """Разрешение администратора пройти тест заново, даже если тест уже закрыт."""

    exam = models.ForeignKey(Exam, on_delete=models.CASCADE, related_name="retakes")
    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                related_name="retakes")
    granted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
                                   null=True, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(_("Пересдача доступна до"))
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def is_valid(self, now=None) -> bool:
        return self.used_at is None and (now or timezone.now()) <= self.expires_at


class TutorSession(models.Model):
    """Разговор студента с ИИ-наставником об одном вопросе своего варианта."""

    item = models.OneToOneField(AttemptItem, on_delete=models.CASCADE, related_name="tutor")
    messages = models.JSONField(default=list)
    solved = models.BooleanField(default=False)
    model = models.CharField(max_length=80, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def student_turns(self) -> int:
        return sum(1 for m in self.messages if m.get("role") == "user")



class KeyCorrection(models.Model):
    """Исправление ключа ответа после экзамена: кто, когда, что было и сколько оценок изменилось."""

    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="key_corrections")
    exam = models.ForeignKey(Exam, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                               related_name="+")
    old_correct = models.JSONField(default=list)
    new_correct = models.JSONField(default=list)
    attempts_rescored = models.PositiveIntegerField(default=0)
    scores_changed = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class PracticeAnswer(models.Model):
    """Ответ в тренировке: не влияет на оценки, нужен для прогресса студента."""

    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                related_name="practice_answers")
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name="+")
    picked_ids = models.JSONField(default=list)
    correct = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


class PilotRequest(models.Model):
    """Заявка вуза или колледжа на пилот с публичной страницы."""

    name = models.CharField(_("Имя и фамилия"), max_length=150)
    role = models.CharField(_("Должность"), max_length=150)
    organization = models.CharField(_("Учебное заведение"), max_length=200)
    email = models.EmailField(_("Эл. почта"))
    phone = models.CharField(_("Телефон"), max_length=40, blank=True)
    students = models.CharField(_("Сколько студентов будут сдавать тесты"), max_length=40, blank=True)
    message = models.TextField(_("Что хотите проверить в пилоте"), blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    handled = models.BooleanField(_("Обработана"), default=False)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("заявка на пилот")
        verbose_name_plural = _("заявки на пилот")

    def __str__(self):
        return f"{self.organization}: {self.name}"


class Appeal(models.Model):
    """Апелляция студента на вопрос после теста. Отвечает преподаватель; если ключ
    неверный, он исправляет его с пересчётом оценок всей группы."""

    class Status(models.TextChoices):
        OPEN = "open", _("Ждёт ответа")
        ACCEPTED = "accepted", _("Принята")
        REJECTED = "rejected", _("Отклонена")

    item = models.OneToOneField(AttemptItem, on_delete=models.CASCADE, related_name="appeal")
    text = models.TextField(_("Почему вы не согласны"), max_length=1500)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    response = models.TextField(_("Ответ преподавателя"), max_length=1500, blank=True)
    answered_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
                                    blank=True, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["status", "-created_at"]
        verbose_name = _("апелляция")
        verbose_name_plural = _("апелляции")


class AttemptEvent(models.Model):
    """Что студент делал во время теста: лента для преподавателя в реальном времени
    и хронология попытки после теста. Нарушения хранятся отдельно, в Violation;
    в ленте они показываются вместе с этими событиями."""

    class Kind(models.TextChoices):
        START = "start", _("Начал тест")
        OPEN = "open", _("Открыл вопрос")
        ANSWER = "answer", _("Ответил")
        CHANGE = "change", _("Изменил ответ")
        CLEAR = "clear", _("Снял ответ")
        RETURN = "return", _("Вернулся на страницу теста")
        BLOCKED = "blocked", _("Действие заблокировано")
        PAUSE = "pause", _("Тест поставлен на паузу")
        RESUME = "resume", _("Преподаватель разрешил продолжить")
        FINISH = "finish", _("Завершил тест")

    attempt = models.ForeignKey(Attempt, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    position = models.PositiveSmallIntegerField(null=True, blank=True)
    detail = models.CharField(max_length=200, blank=True)
    correct = models.BooleanField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["created_at", "id"]
        verbose_name = _("действие на тесте")
        verbose_name_plural = _("действия на тесте")
