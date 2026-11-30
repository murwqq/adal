"""Публичные страницы: главная для гостей, заявка на пилот, справка."""
import time

from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _

from exams.views import dashboard

from .forms import PilotForm

PILOT_LIMIT = 3          # заявок с одного браузера
PILOT_WINDOW = 60 * 60   # за час


def home(request):
    """Вошедший пользователь видит свою главную, гость видит рассказ об Адал."""
    if request.user.is_authenticated:
        return dashboard(request)
    return render(request, "pages/landing.html")


def pilot(request):
    form = PilotForm(request.POST or None)
    if request.method == "POST":
        now = time.time()
        recent = [t for t in request.session.get("pilot_sent", []) if now - t < PILOT_WINDOW]
        if len(recent) >= PILOT_LIMIT:
            messages.error(request, _("Заявка уже отправлена. Мы свяжемся с вами."))
            return redirect("pages:pilot")
        if form.is_valid():
            form.save()
            request.session["pilot_sent"] = recent + [now]
            return redirect("pages:pilot_thanks")
    return render(request, "pages/pilot.html", {"form": form})


def pilot_thanks(request):
    return render(request, "pages/pilot_thanks.html")


def help_page(request):
    return render(request, "pages/help.html")
