from django.conf import settings


class SecurityHeadersMiddleware:
    """Заголовки, которых нет во встроенной защите Django.

    * Permissions-Policy: сайту не нужны камера, микрофон и геолокация, и браузер их не даст.
    * Страницы для вошедших пользователей не кэшируются: в компьютерном классе следующий
      студент не откроет кнопкой «Назад» чужие оценки или ответы после выхода предыдущего.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        policy = getattr(settings, "PERMISSIONS_POLICY", "")
        if policy:
            response.setdefault("Permissions-Policy", policy)
        user = getattr(request, "user", None)
        if (user is not None and user.is_authenticated
                and response.get("Content-Type", "").startswith("text/html")):
            response["Cache-Control"] = "no-store, private"
        return response
