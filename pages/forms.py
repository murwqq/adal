from django import forms
from django.utils.translation import gettext_lazy as _

from exams.models import PilotRequest


class PilotForm(forms.ModelForm):
    # Поле-ловушка: человек его не видит, бот заполняет.
    website = forms.CharField(required=False, widget=forms.TextInput(
        attrs={"tabindex": "-1", "autocomplete": "off"}))

    class Meta:
        model = PilotRequest
        fields = ["name", "role", "organization", "email", "phone", "students", "message"]
        widgets = {
            "name": forms.TextInput(attrs={"autocomplete": "name"}),
            "email": forms.EmailInput(attrs={"autocomplete": "email"}),
            "phone": forms.TextInput(attrs={"autocomplete": "tel", "inputmode": "tel"}),
            "organization": forms.TextInput(attrs={"autocomplete": "organization"}),
            "message": forms.Textarea(attrs={"rows": 4}),
        }

    def clean(self):
        data = super().clean()
        if data.get("website"):
            raise forms.ValidationError(_("Не удалось отправить заявку. Попробуйте ещё раз"))
        return data
