from django import forms
from django.utils.translation import gettext_lazy as _

from accounts.models import User
from exams.models import Subject

from .models import (Department, Faculty, Lesson, LessonKind, Offering, PlanItem, Program, ScheduleSlot,
                     StudentRecord, StudyGroup, Term)


def dash_blanks(form):
    """Пустой вариант в списках — просто прочерк, а не «- Select an option -» без перевода."""
    for field in form.fields.values():
        if isinstance(field, forms.ModelChoiceField):
            field.empty_label = "—"
        elif isinstance(field, forms.ChoiceField):
            choices = [(v, lbl) for v, lbl in field.choices if v != ""]
            field.choices = choices if field.required else [("", "—")] + choices


class DashMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        dash_blanks(self)


def teachers():
    return User.objects.filter(role__in=[User.Role.TEACHER, User.Role.ADMIN], is_active=True).order_by(
        "last_name", "first_name")


class TeacherChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return obj.full_name


class LessonForm(forms.Form):
    date = forms.DateField(label=_("Дата"), widget=forms.DateInput(attrs={"type": "date"}))
    pair = forms.TypedChoiceField(label=_("Пара"), coerce=int,
                                  choices=[(i, str(i)) for i in range(1, 8)])
    kind = forms.ChoiceField(label=_("Вид занятия"), choices=LessonKind.choices)
    topic = forms.CharField(label=_("Тема занятия"), max_length=250, required=False)


class RecordForm(DashMixin, forms.ModelForm):
    extra_time_percent = forms.IntegerField(
        label=_("Дополнительное время на тестах, %"), min_value=0, max_value=300, required=False,
        help_text=_("Например, 50: в полтора раза больше времени на каждом тесте. 0 — без особых условий"))

    class Meta:
        model = StudentRecord
        fields = ["status", "record_book", "funding", "note"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["extra_time_percent"].initial = self.instance.student.extra_time_percent

    def save(self, commit=True):
        record = super().save(commit)
        student = record.student
        student.extra_time_percent = self.cleaned_data.get("extra_time_percent") or 0
        student.save(update_fields=["extra_time_percent"])
        return record


# ---------- Настройка учебного процесса (деканат) ----------

class TermForm(DashMixin, forms.ModelForm):
    class Meta:
        model = Term
        fields = ["year_start", "number", "starts", "ends", "registration_open"]
        widgets = {"starts": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "ends": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}
        help_texts = {"year_start": _("Например, 2026 для учебного года 2026–2027")}

    def clean(self):
        data = super().clean()
        if data.get("starts") and data.get("ends") and data["ends"] <= data["starts"]:
            raise forms.ValidationError(_("Конец семестра должен быть позже начала"))
        return data


class FacultyForm(DashMixin, forms.ModelForm):
    class Meta:
        model = Faculty
        fields = ["name"]


class ProgramForm(DashMixin, forms.ModelForm):
    class Meta:
        model = Program
        fields = ["code", "name", "faculty", "duration_years"]


class SubjectPickMixin:
    """Дисциплину можно выбрать из списка или сразу ввести новую."""

    def add_subject_fields(self):
        self.fields["subject"].required = False
        self.fields["subject"].queryset = Subject.objects.order_by("name")
        self.fields["new_subject"] = forms.CharField(
            label=_("или новая дисциплина"), max_length=150, required=False)
        order = list(self.fields)
        order.remove("new_subject")
        order.insert(order.index("subject") + 1, "new_subject")
        self.order_fields(order)

    def clean_subject_pair(self, data):
        name = (data.get("new_subject") or "").strip()
        if name:
            data["subject"] = (Subject.objects.filter(name__iexact=name).first()
                               or Subject.objects.create(name=name))
        if not data.get("subject"):
            self.add_error("subject", _("Выберите дисциплину или введите название новой"))
        return data

    def save_subject(self):
        return self.cleaned_data["subject"]


class PlanItemForm(SubjectPickMixin, DashMixin, forms.ModelForm):
    class Meta:
        model = PlanItem
        fields = ["subject", "semester", "credits", "component", "control"]

    def __init__(self, *args, program=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.program = program
        self.add_subject_fields()

    def clean(self):
        data = self.clean_subject_pair(super().clean())
        subject, semester = data.get("subject"), data.get("semester")
        if subject and subject.pk and semester and PlanItem.objects.filter(
                program=self.program, subject=subject, semester=semester).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(_("Эта дисциплина уже есть в плане этого семестра"))
        return data

    def save(self, commit=True):
        item = super().save(commit=False)
        item.subject = self.save_subject()
        item.program = self.program
        if commit:
            item.save()
        return item


class GroupForm(DashMixin, forms.ModelForm):
    curator = TeacherChoice(queryset=User.objects.none(), required=False, label=_("Эдвайзер"))

    class Meta:
        model = StudyGroup
        fields = ["name", "program", "admission_year", "study_language", "curator"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["curator"].queryset = teachers()

    def clean_name(self):
        return self.cleaned_data["name"].strip()


class AddStudentsForm(forms.Form):
    iins = forms.CharField(
        label=_("ИИН студентов"), widget=forms.Textarea(attrs={"rows": 4}),
        help_text=_("По одному или через пробел, запятую. Студент переходит в эту группу."))

    def clean_iins(self):
        import re
        values = re.findall(r"\d{12}", self.cleaned_data["iins"])
        if not values:
            raise forms.ValidationError(_("Не найдено ни одного ИИН из 12 цифр"))
        return values


class GroupCheckboxes(forms.ModelMultipleChoiceField):
    widget = forms.CheckboxSelectMultiple


class OfferingForm(SubjectPickMixin, DashMixin, forms.ModelForm):
    teacher = TeacherChoice(queryset=User.objects.none(), label=_("Преподаватель"))
    groups = GroupCheckboxes(queryset=StudyGroup.objects.none(), label=_("Группы"))

    class Meta:
        model = Offering
        fields = ["subject", "teacher", "groups", "credits", "component", "control", "capacity"]

    def __init__(self, *args, term=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.term = term
        self.fields["teacher"].queryset = teachers()
        self.fields["groups"].queryset = StudyGroup.objects.order_by("name")
        self.add_subject_fields()

    def clean(self):
        data = self.clean_subject_pair(super().clean())
        if data.get("capacity") and data.get("component") != "kv":
            self.add_error("capacity", _("Лимит мест бывает только у дисциплин по выбору"))
        return data

    def save(self, commit=True):
        offering = super().save(commit=False)
        offering.subject = self.save_subject()
        if self.term is not None:
            offering.term = self.term
        offering.save()
        self.save_m2m()
        return offering


class SlotForm(DashMixin, forms.ModelForm):
    class Meta:
        model = ScheduleSlot
        fields = ["weekday", "pair", "kind", "room", "weeks"]
        widgets = {"pair": forms.Select(choices=[(i, str(i)) for i in range(1, 8)])}


class TeacherCheckboxes(forms.ModelMultipleChoiceField):
    widget = forms.CheckboxSelectMultiple

    def label_from_instance(self, obj):
        return obj.full_name


class DepartmentForm(DashMixin, forms.ModelForm):
    head = TeacherChoice(queryset=User.objects.none(), required=False, label=_("Заведующий кафедрой"))
    teachers = TeacherCheckboxes(queryset=User.objects.none(), required=False, label=_("Преподаватели"))

    class Meta:
        model = Department
        fields = ["name", "faculty", "head", "teachers"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["head"].queryset = teachers()
        self.fields["teachers"].queryset = teachers()
        dash_blanks(self)


__all__ = ["LessonForm", "RecordForm", "Lesson"]
