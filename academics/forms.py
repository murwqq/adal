from django import forms
from django.utils.translation import gettext_lazy as _

from .models import Lesson, LessonKind, StudentRecord


class LessonForm(forms.Form):
    date = forms.DateField(label=_("Дата"), widget=forms.DateInput(attrs={"type": "date"}))
    pair = forms.TypedChoiceField(label=_("Пара"), coerce=int,
                                  choices=[(i, str(i)) for i in range(1, 8)])
    kind = forms.ChoiceField(label=_("Вид занятия"), choices=LessonKind.choices)
    topic = forms.CharField(label=_("Тема занятия"), max_length=250, required=False)


class RecordForm(forms.ModelForm):
    class Meta:
        model = StudentRecord
        fields = ["status", "record_book", "funding", "note"]


__all__ = ["LessonForm", "RecordForm", "Lesson"]
