from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.views.decorators.http import require_GET

from .models import StoredFile


def can_view(user, name: str) -> bool:
    """Кто может открыть файл.

    * Преподаватели и администраторы видят всё: им нужны картинки вопросов и фото студентов.
    * Студент видит свою аватарку и картинки только тех вопросов, которые ему уже выпадали
      в тесте или открыты в тренировке (то есть из закрытых тестов). Картинку вопроса из
      будущего экзамена заранее по ссылке не открыть.
    """
    if user.is_teacher:
        return True
    if name.startswith("avatars/"):
        return bool(user.avatar) and user.avatar.name == name
    if name.startswith("questions/"):
        from exams.models import AttemptItem, Question
        from exams.services import practice_pool, practice_subjects
        question = Question.objects.filter(image=name).only("pk", "subject_id").first()
        if question is None:
            return False
        if AttemptItem.objects.filter(attempt__student=user, question=question).exists():
            return True
        return any(s.pk == question.subject_id and practice_pool(s.pk).filter(pk=question.pk).exists()
                   for s in practice_subjects(user))
    return False


@login_required
@require_GET
def serve(request, name):
    if not can_view(request.user, name):
        raise Http404  # не подсказываем, существует ли файл
    obj = StoredFile.objects.filter(name=name).only("content", "content_type").first()
    if obj is None:
        raise Http404
    response = HttpResponse(bytes(obj.content), content_type=obj.content_type)
    # Только браузер самого пользователя, без общих кэшей; имена файлов не меняются.
    response["Cache-Control"] = "private, max-age=86400"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Disposition"] = "inline"
    return response
