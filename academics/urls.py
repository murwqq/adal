from django.urls import path

from . import views

app_name = "academics"

urlpatterns = [
    path("journal/", views.journal_list, name="journal"),
    path("journal/<int:pk>/", views.journal_detail, name="journal_detail"),
    path("journal/<int:pk>/history/", views.journal_history, name="journal_history"),
    path("journal/<int:pk>/sheet/", views.grade_sheet, name="grade_sheet"),
    path("journal/<int:pk>/lessons/", views.lessons, name="lessons"),
    path("lessons/<int:pk>/", views.lesson, name="lesson"),
    path("schedule/slot/<int:pk>/mark/", views.lesson_from_slot, name="lesson_from_slot"),
    path("schedule/", views.schedule, name="schedule"),
    path("grades/", views.my_grades, name="my_grades"),
    path("transcript/", views.transcript, name="transcript"),
    path("plan/", views.study_plan, name="study_plan"),
    path("registration/", views.registration, name="registration"),
    path("dean/", views.dean, name="dean"),
    path("dean/groups/<int:pk>/", views.dean_group, name="dean_group"),
    path("dean/students/<int:pk>/", views.dean_student, name="dean_student"),
    path("dean/students/<int:pk>/transcript/", views.transcript, name="dean_transcript"),
]
