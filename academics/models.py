"""Учебный процесс вуза: группы, семестры, учебный план, журнал, расписание,
посещаемость и контингент. Экзамены Адала остаются в приложении exams, а их
результаты переносятся в журнал."""
from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from exams.models import Exam, Subject

USER = settings.AUTH_USER_MODEL


class Faculty(models.Model):
    name = models.CharField(_("Название"), max_length=200, unique=True)

    class Meta:
        ordering = ["name"]
        verbose_name = _("факультет")
        verbose_name_plural = _("факультеты")

    def __str__(self):
        return self.name


class Program(models.Model):
    """Образовательная программа (специальность)."""

    code = models.CharField(_("Шифр"), max_length=20, unique=True)
    name = models.CharField(_("Название"), max_length=200)
    faculty = models.ForeignKey(Faculty, on_delete=models.PROTECT, related_name="programs",
                                verbose_name=_("Факультет"))
    duration_years = models.PositiveSmallIntegerField(_("Лет обучения"), default=4)

    class Meta:
        ordering = ["code"]
        verbose_name = _("образовательная программа")
        verbose_name_plural = _("образовательные программы")

    def __str__(self):
        return f"{self.code} {self.name}"


class StudyGroup(models.Model):
    """Академическая группа. Студенты привязаны к ней по полю «Группа» в профиле."""

    name = models.CharField(_("Название"), max_length=30, unique=True)
    program = models.ForeignKey(Program, on_delete=models.PROTECT, related_name="groups",
                                verbose_name=_("Образовательная программа"))
    admission_year = models.PositiveSmallIntegerField(_("Год поступления"))
    study_language = models.CharField(_("Язык обучения"), max_length=2, default="kk",
                                      choices=[("kk", "Қазақша"), ("ru", "Русский"), ("en", "English")])
    curator = models.ForeignKey(USER, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name="curated_groups", verbose_name=_("Эдвайзер"))

    class Meta:
        ordering = ["name"]
        verbose_name = _("группа")
        verbose_name_plural = _("группы")

    def __str__(self):
        return self.name

    def students(self):
        from accounts.models import User
        return User.objects.filter(role=User.Role.STUDENT, group=self.name, is_active=True)

    def course(self, term=None) -> int:
        term = term or Term.current()
        year = term.year_start if term else timezone.localdate().year
        return max(1, year - self.admission_year + 1)


class Term(models.Model):
    """Академический период: семестр учебного года."""

    year_start = models.PositiveSmallIntegerField(_("Учебный год начинается"))
    number = models.PositiveSmallIntegerField(_("Семестр"), choices=[(1, _("1 семестр")), (2, _("2 семестр"))])
    starts = models.DateField(_("Начало"))
    ends = models.DateField(_("Конец"))
    registration_open = models.BooleanField(_("Открыта запись на дисциплины"), default=False)

    class Meta:
        ordering = ["-year_start", "-number"]
        unique_together = [("year_start", "number")]
        verbose_name = _("семестр")
        verbose_name_plural = _("семестры")

    def __str__(self):
        return f"{self.year_start}–{self.year_start + 1}, {self.get_number_display()}"

    @classmethod
    def current(cls, today=None):
        today = today or timezone.localdate()
        term = cls.objects.filter(starts__lte=today, ends__gte=today).first()
        return term or cls.objects.filter(starts__lte=today).first() or cls.objects.last()

    def semester_for(self, admission_year: int) -> int:
        """Номер семестра с начала обучения: 1-й курс осенью это 1 семестр."""
        return (self.year_start - admission_year) * 2 + self.number


class Component(models.TextChoices):
    REQUIRED = "ok", _("Обязательный компонент")
    UNIVERSITY = "vk", _("Вузовский компонент")
    ELECTIVE = "kv", _("Компонент по выбору")


class Control(models.TextChoices):
    EXAM = "exam", _("Экзамен")
    CREDIT = "credit", _("Дифференцированный зачёт")


class PlanItem(models.Model):
    """Строка рабочего учебного плана программы."""

    program = models.ForeignKey(Program, on_delete=models.CASCADE, related_name="plan",
                                verbose_name=_("Образовательная программа"))
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="plan_items",
                                verbose_name=_("Дисциплина"))
    semester = models.PositiveSmallIntegerField(_("Семестр обучения"),
                                                validators=[MinValueValidator(1), MaxValueValidator(12)])
    credits = models.PositiveSmallIntegerField(_("Кредиты ECTS"), default=5)
    component = models.CharField(_("Компонент"), max_length=2, choices=Component.choices,
                                 default=Component.REQUIRED)
    control = models.CharField(_("Форма контроля"), max_length=6, choices=Control.choices,
                               default=Control.EXAM)

    class Meta:
        ordering = ["program", "semester", "subject__name"]
        unique_together = [("program", "subject", "semester")]
        verbose_name = _("дисциплина учебного плана")
        verbose_name_plural = _("учебный план")

    def __str__(self):
        return f"{self.program.code}: {self.subject} ({self.semester})"


class Offering(models.Model):
    """Дисциплина в семестре у конкретного преподавателя: это одна ведомость и один журнал."""

    term = models.ForeignKey(Term, on_delete=models.PROTECT, related_name="offerings",
                             verbose_name=_("Семестр"))
    subject = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name="offerings",
                                verbose_name=_("Дисциплина"))
    teacher = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="offerings",
                                verbose_name=_("Преподаватель"))
    groups = models.ManyToManyField(StudyGroup, related_name="offerings", blank=True,
                                    verbose_name=_("Группы"))
    credits = models.PositiveSmallIntegerField(_("Кредиты ECTS"), default=5)
    component = models.CharField(_("Компонент"), max_length=2, choices=Component.choices,
                                 default=Component.REQUIRED)
    control = models.CharField(_("Форма контроля"), max_length=6, choices=Control.choices,
                               default=Control.EXAM)
    capacity = models.PositiveSmallIntegerField(_("Мест для записи"), null=True, blank=True,
                                                help_text=_("Только для дисциплин по выбору"))
    closed_at = models.DateTimeField(_("Ведомость закрыта"), null=True, blank=True)
    closed_by = models.ForeignKey(USER, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name="+")

    class Meta:
        ordering = ["subject__name"]
        verbose_name = _("дисциплина семестра")
        verbose_name_plural = _("дисциплины семестра")

    def __str__(self):
        return f"{self.subject} · {self.term}"

    @property
    def is_elective(self) -> bool:
        return self.component == Component.ELECTIVE

    @property
    def is_closed(self) -> bool:
        return self.closed_at is not None


class Enrollment(models.Model):
    """Студент в ведомости. Итог записывается при закрытии ведомости и идёт в транскрипт."""

    offering = models.ForeignKey(Offering, on_delete=models.CASCADE, related_name="enrollments")
    student = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="enrollments")
    chosen = models.BooleanField(_("Записался сам"), default=False)
    created_at = models.DateTimeField(default=timezone.now)
    final_score = models.PositiveSmallIntegerField(_("Итоговая оценка"), null=True, blank=True)
    letter = models.CharField(_("Буквенная оценка"), max_length=2, blank=True)
    points = models.DecimalField(_("Баллы GPA"), max_digits=3, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ["student__last_name", "student__first_name"]
        unique_together = [("offering", "student")]
        verbose_name = _("студент в ведомости")
        verbose_name_plural = _("студенты в ведомостях")

    def __str__(self):
        return f"{self.student} · {self.offering}"


class Grade(models.Model):
    class Column(models.TextChoices):
        RK1 = "rk1", _("РК1")
        RK2 = "rk2", _("РК2")
        EXAM = "exam", _("Экзамен")

    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="grades")
    column = models.CharField(max_length=4, choices=Column.choices)
    value = models.PositiveSmallIntegerField(validators=[MaxValueValidator(100)])
    exam = models.ForeignKey(Exam, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                             verbose_name=_("Взято из теста"))
    updated_by = models.ForeignKey(USER, on_delete=models.SET_NULL, null=True, related_name="+")
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [("enrollment", "column")]
        verbose_name = _("оценка")
        verbose_name_plural = _("оценки")


class GradeChange(models.Model):
    """Журнал изменений: любое изменение оценки видно, кто и когда его сделал."""

    enrollment = models.ForeignKey(Enrollment, on_delete=models.CASCADE, related_name="changes")
    column = models.CharField(max_length=4, choices=Grade.Column.choices)
    old = models.PositiveSmallIntegerField(null=True, blank=True)
    new = models.PositiveSmallIntegerField(null=True, blank=True)
    source = models.CharField(max_length=120, blank=True)
    author = models.ForeignKey(USER, on_delete=models.SET_NULL, null=True, related_name="+")
    ip = models.GenericIPAddressField(_("IP-адрес"), null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("изменение оценки")
        verbose_name_plural = _("изменения оценок")


class LessonKind(models.TextChoices):
    LECTURE = "lecture", _("Лекция")
    PRACTICE = "practice", _("Практика")
    LAB = "lab", _("Лабораторная")
    OFFICE = "office", _("СРСП")


class ScheduleSlot(models.Model):
    class Weekday(models.IntegerChoices):
        MON = 1, _("Понедельник")
        TUE = 2, _("Вторник")
        WED = 3, _("Среда")
        THU = 4, _("Четверг")
        FRI = 5, _("Пятница")
        SAT = 6, _("Суббота")

    class Weeks(models.TextChoices):
        ALL = "all", _("Каждую неделю")
        ODD = "odd", _("Нечётные недели")
        EVEN = "even", _("Чётные недели")

    offering = models.ForeignKey(Offering, on_delete=models.CASCADE, related_name="slots",
                                 verbose_name=_("Дисциплина"))
    weekday = models.PositiveSmallIntegerField(_("День"), choices=Weekday.choices)
    pair = models.PositiveSmallIntegerField(_("Пара"), validators=[MinValueValidator(1), MaxValueValidator(7)])
    kind = models.CharField(_("Вид занятия"), max_length=8, choices=LessonKind.choices,
                            default=LessonKind.LECTURE)
    room = models.CharField(_("Аудитория"), max_length=30, blank=True)
    weeks = models.CharField(_("Недели"), max_length=4, choices=Weeks.choices, default=Weeks.ALL)

    class Meta:
        ordering = ["weekday", "pair"]
        verbose_name = _("занятие в расписании")
        verbose_name_plural = _("расписание")

    def __str__(self):
        return f"{self.get_weekday_display()}, {self.pair}: {self.offering.subject}"


class Lesson(models.Model):
    """Проведённое занятие: по нему отмечается посещаемость."""

    offering = models.ForeignKey(Offering, on_delete=models.CASCADE, related_name="lessons")
    date = models.DateField(_("Дата"))
    pair = models.PositiveSmallIntegerField(_("Пара"), validators=[MinValueValidator(1), MaxValueValidator(7)])
    kind = models.CharField(_("Вид занятия"), max_length=8, choices=LessonKind.choices,
                            default=LessonKind.LECTURE)
    topic = models.CharField(_("Тема занятия"), max_length=250, blank=True)

    class Meta:
        ordering = ["-date", "-pair"]
        unique_together = [("offering", "date", "pair")]
        verbose_name = _("занятие")
        verbose_name_plural = _("занятия")

    def __str__(self):
        return f"{self.offering.subject}, {self.date:%d.%m}, {self.pair}"


class Attendance(models.Model):
    class Status(models.TextChoices):
        PRESENT = "p", _("Был")
        LATE = "l", _("Опоздал")
        ABSENT = "a", _("Не был")
        EXCUSED = "e", _("Уважительная причина")

    lesson = models.ForeignKey(Lesson, on_delete=models.CASCADE, related_name="marks")
    student = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="attendance")
    status = models.CharField(max_length=1, choices=Status.choices, default=Status.PRESENT)

    class Meta:
        unique_together = [("lesson", "student")]
        verbose_name = _("отметка посещаемости")
        verbose_name_plural = _("посещаемость")


class StudentRecord(models.Model):
    """Карточка студента в деканате: статус обучения и номер зачётной книжки."""

    class Status(models.TextChoices):
        STUDYING = "studying", _("Обучается")
        LEAVE = "leave", _("Академический отпуск")
        EXPELLED = "expelled", _("Отчислен")
        GRADUATED = "graduated", _("Выпускник")

    student = models.OneToOneField(USER, on_delete=models.CASCADE, related_name="record")
    record_book = models.CharField(_("Номер зачётной книжки"), max_length=20, blank=True)
    status = models.CharField(_("Статус"), max_length=10, choices=Status.choices, default=Status.STUDYING)
    funding = models.CharField(_("Основа обучения"), max_length=10, default="grant",
                               choices=[("grant", _("Грант")), ("paid", _("Платное"))])
    note = models.CharField(_("Примечание"), max_length=250, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("карточка студента")
        verbose_name_plural = _("контингент")

    def __str__(self):
        return str(self.student)


class Department(models.Model):
    """Кафедра: заведующий видит результаты и анализ тестов своих преподавателей (только просмотр)."""

    name = models.CharField(_("Название"), max_length=200, unique=True)
    faculty = models.ForeignKey(Faculty, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name="departments", verbose_name=_("Факультет"))
    head = models.ForeignKey(USER, on_delete=models.SET_NULL, null=True, blank=True,
                             related_name="headed_departments", verbose_name=_("Заведующий кафедрой"))
    teachers = models.ManyToManyField(USER, blank=True, related_name="departments",
                                      verbose_name=_("Преподаватели"))

    class Meta:
        ordering = ["name"]
        verbose_name = _("кафедра")
        verbose_name_plural = _("кафедры")

    def __str__(self):
        return self.name


def heads_department_of(user, teacher) -> bool:
    """Заведует ли user кафедрой, где работает teacher."""
    if not getattr(user, "is_authenticated", False):
        return False
    return Department.objects.filter(head=user, teachers=teacher).exists()
