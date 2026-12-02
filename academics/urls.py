from django.urls import path

from . import setup_views, views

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
    path("dean/setup/", setup_views.offerings, name="setup_offerings"),
    path("dean/setup/offerings/new/", setup_views.offering_new, name="setup_offering_new"),
    path("dean/setup/offerings/<int:pk>/", setup_views.offering, name="setup_offering"),
    path("dean/setup/terms/", setup_views.terms, name="setup_terms"),
    path("dean/setup/terms/<int:pk>/", setup_views.term_edit, name="setup_term"),
    path("dean/setup/programs/", setup_views.programs, name="setup_programs"),
    path("dean/setup/programs/<int:pk>/", setup_views.program, name="setup_program"),
    path("dean/setup/groups/", setup_views.groups, name="setup_groups"),
    path("dean/setup/groups/<int:pk>/", setup_views.group, name="setup_group"),
    path("dean/setup/departments/", setup_views.departments, name="setup_departments"),
    path("dean/setup/departments/<int:pk>/", setup_views.departments, name="setup_department"),
]
