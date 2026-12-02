from django.contrib import admin

from .models import Appeal, Attempt, Choice, Exam, KeyCorrection, PilotRequest, Question, Subject, Violation


class ChoiceInline(admin.TabularInline):
    model = Choice
    extra = 0


@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    list_display = ["text", "subject", "kind", "topic", "difficulty", "author", "is_active"]
    list_filter = ["subject", "difficulty", "is_active"]
    search_fields = ["text", "topic"]
    inlines = [ChoiceInline]


@admin.register(Exam)
class ExamAdmin(admin.ModelAdmin):
    list_display = ["title", "subject", "author", "opens_at", "closes_at", "is_published"]
    list_filter = ["subject", "is_published"]


@admin.register(Attempt)
class AttemptAdmin(admin.ModelAdmin):
    list_display = ["student", "exam", "status", "score", "max_score", "violation_count"]
    list_filter = ["status", "exam"]


@admin.register(Subject)
class SubjectAdmin(admin.ModelAdmin):
    search_fields = ["name"]
admin.site.register(Violation)


@admin.register(KeyCorrection)
class KeyCorrectionAdmin(admin.ModelAdmin):
    list_display = ["question", "exam", "author", "attempts_rescored", "scores_changed", "created_at"]
    list_filter = ["exam"]


@admin.register(PilotRequest)
class PilotRequestAdmin(admin.ModelAdmin):
    list_display = ["organization", "name", "role", "email", "phone", "students", "created_at", "handled"]
    list_filter = ["handled"]
    list_editable = ["handled"]
    search_fields = ["organization", "name", "email"]


@admin.register(Appeal)
class AppealAdmin(admin.ModelAdmin):
    list_display = ["item", "status", "created_at", "answered_at"]
    list_filter = ["status"]
