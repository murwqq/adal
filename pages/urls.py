from django.urls import path

from . import views

app_name = "pages"

urlpatterns = [
    path("pilot/", views.pilot, name="pilot"),
    path("pilot/thanks/", views.pilot_thanks, name="pilot_thanks"),
    path("help/", views.help_page, name="help"),
]
