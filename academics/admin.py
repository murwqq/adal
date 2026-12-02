from django.contrib import admin

from . import models


@admin.register(models.Faculty)
class FacultyAdmin(admin.ModelAdmin):
    search_fields = ["name"]


class PlanInline(admin.TabularInline):
    model = models.PlanItem
    extra = 0
    autocomplete_fields = ["subject"]


@admin.register(models.Program)
class ProgramAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "faculty", "duration_years"]
    search_fields = ["code", "name"]
    inlines = [PlanInline]


@admin.register(models.StudyGroup)
class StudyGroupAdmin(admin.ModelAdmin):
    list_display = ["name", "program", "admission_year", "study_language", "curator"]
    list_filter = ["program", "admission_year"]
    search_fields = ["name"]


@admin.register(models.Term)
class TermAdmin(admin.ModelAdmin):
    list_display = ["__str__", "starts", "ends", "registration_open"]
    list_editable = ["registration_open"]


class SlotInline(admin.TabularInline):
    model = models.ScheduleSlot
    extra = 0


@admin.register(models.Offering)
class OfferingAdmin(admin.ModelAdmin):
    list_display = ["subject", "term", "teacher", "credits", "component", "control", "closed_at"]
    list_filter = ["term", "component", "control"]
    search_fields = ["subject__name", "teacher__last_name"]
    filter_horizontal = ["groups"]
    inlines = [SlotInline]
    actions = ["fill_from_groups"]

    @admin.action(description="Добавить в ведомость студентов из групп")
    def fill_from_groups(self, request, queryset):
        from .services import sync_enrollments
        n = sum(sync_enrollments(o) for o in queryset)
        self.message_user(request, f"Добавлено студентов: {n}")

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        from .services import sync_enrollments
        sync_enrollments(form.instance)


@admin.register(models.StudentRecord)
class StudentRecordAdmin(admin.ModelAdmin):
    list_display = ["student", "record_book", "status", "funding"]
    list_filter = ["status", "funding"]
    search_fields = ["student__last_name", "student__iin", "record_book"]


admin.site.register(models.Enrollment)
admin.site.register(models.GradeChange)


@admin.register(models.Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = ["name", "faculty", "head"]
    filter_horizontal = ["teachers"]
