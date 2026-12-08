"""Ограничение частоты запросов: один клиент не может завалить сервер запросами.

Обычный студент на тесте делает около десяти запросов в минуту (пинг раз в 15 секунд,
сохранение ответа, открытие вопроса). Скрипт, который долбит сервер сотнями запросов,
получает ответ 429 сразу, до обращения к базе.

Счёт ведётся в памяти экземпляра сервера, без базы: проверка ничего не стоит даже под
нагрузкой. На Vercel экземпляров несколько, поэтому лимит приблизительный, но запросы
одного клиента обычно попадают на уже прогретый экземпляр. Защиту от DDoS на уровне сети
Vercel делает сам, до того как запрос дойдёт до Python.

Вошедших считаем по пользователю, а не по адресу: в компьютерном классе у всех
студентов один внешний IP. Анонимов считаем по адресу с большим запасом на такой класс.
"""
import threading
import time

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.utils.translation import gettext as _

WINDOW = 60  # секунд
_lock = threading.Lock()
_counters: dict[str, list] = {}  # ключ → [начало окна, число запросов]


def reset() -> None:
    with _lock:
        _counters.clear()


def _hit(key: str, now: float) -> int:
    with _lock:
        if len(_counters) > 50_000:  # не даём словарю расти бесконечно
            for k in [k for k, v in _counters.items() if now - v[0] >= WINDOW]:
                del _counters[k]
        slot = _counters.get(key)
        if slot is None or now - slot[0] >= WINDOW:
            _counters[key] = [now, 1]
            return 1
        slot[1] += 1
        return slot[1]


class RateLimitMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        limits = getattr(settings, "RATE_LIMITS", None) or {}
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            key, limit = f"u{user.pk}", limits.get("user")
        else:
            from exams.views import client_ip
            key, limit = f"a{client_ip(request) or '-'}", limits.get("anon")
        if limit and _hit(key, time.monotonic()) > limit:
            message = _("Слишком много запросов. Подождите минуту и попробуйте снова.")
            wants_json = (request.headers.get("Accept", "").startswith("application/json")
                          or request.content_type == "application/json")
            response = (JsonResponse({"ok": False, "error": message}, status=429) if wants_json
                        else HttpResponse(message, status=429, content_type="text/plain; charset=utf-8"))
            response["Retry-After"] = str(WINDOW)
            return response
        return self.get_response(request)
