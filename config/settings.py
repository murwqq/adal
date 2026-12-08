"""Настройки проекта «Адал» — платформа честного тестирования."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Секретный ключ берётся из переменной окружения (требование пособия, 5.4).
# На Vercel приложение работает в демо-режиме (см. docs/08-install.md).
ON_VERCEL = bool(os.environ.get("VERCEL"))

SECRET_KEY = os.environ.get(
    "DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me-in-production"
)
if ON_VERCEL and "DJANGO_SECRET_KEY" not in os.environ:
    # Ключ разработки лежит в открытом репозитории: с ним можно подделать сессию.
    raise RuntimeError("Задайте переменную окружения DJANGO_SECRET_KEY в настройках Vercel")
DEBUG = os.environ.get("DJANGO_DEBUG", "0" if ON_VERCEL else "1") == "1"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost,testserver").split(",")
if ON_VERCEL:
    ALLOWED_HOSTS += [".vercel.app"]
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accounts",
    "exams",
    "files",
    "academics",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.ratelimit.RateLimitMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "accounts.middleware.SecurityHeadersMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# Запросов в минуту от одного клиента (см. accounts/ratelimit.py). Студенту на тесте нужно
# около десяти, преподавателю на наблюдении — около тридцати. Анонимов считаем по IP,
# а за одним IP может сидеть целый компьютерный класс, отсюда большой запас.
RATE_LIMITS = {"user": 300, "anon": 1500}

def _is_pooled(url: str) -> bool:
    """Адрес пула соединений Neon (PgBouncer) содержит «-pooler» в имени хоста."""
    from urllib.parse import urlsplit
    return "-pooler" in (urlsplit(url).hostname or "")


def _database_from_url(url: str) -> dict:
    """postgres://user:password@host:5432/name?sslmode=require → настройки Django.

    Соединение живёт между запросами (CONN_MAX_AGE) и проверяется перед повторным
    использованием (CONN_HEALTH_CHECKS): когда тест пишут сотни студентов, новое
    TLS-подключение к базе на каждый запрос — главный тормоз и риск упереться в лимит
    соединений Neon. Через пул PgBouncer в режиме транзакций серверные курсоры не работают,
    поэтому для него они выключены."""
    from urllib.parse import parse_qsl, unquote, urlsplit
    parts = urlsplit(url)
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(parts.path.lstrip("/")),
        "USER": unquote(parts.username or ""),
        "PASSWORD": unquote(parts.password or ""),
        "HOST": parts.hostname or "",
        "PORT": str(parts.port or ""),
        "OPTIONS": dict(parse_qsl(parts.query)),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
        "DISABLE_SERVER_SIDE_CURSORS": _is_pooled(url),
    }


# С переменной DATABASE_URL (например, база Neon на Vercel) данные хранятся
# в PostgreSQL и не пропадают. Без неё работает локальная SQLite.
# Запросы сайта идут через пул соединений Neon, если он есть: он держит тысячи клиентов
# на нескольких настоящих соединениях. Миграции при холодном старте идут через прямое
# подключение (алиас «direct»): через пул блокировка миграций может остаться висеть
# на чужом соединении.
_DB_URLS = [os.environ.get(k) for k in ("DATABASE_URL", "POSTGRES_URL", "DATABASE_URL_UNPOOLED",
                                         "POSTGRES_URL_NON_POOLING")]
_DB_URLS = [u for u in _DB_URLS if u]
POOLED_DATABASE_URL = next((u for u in _DB_URLS if _is_pooled(u)), None)
DIRECT_DATABASE_URL = next((u for u in _DB_URLS if not _is_pooled(u)), None)
DATABASE_URL = POOLED_DATABASE_URL or DIRECT_DATABASE_URL
DATABASES = {
    "default": _database_from_url(DATABASE_URL) if DATABASE_URL else {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.environ.get("DJANGO_DB_PATH", BASE_DIR / "db.sqlite3"),
    }
}
if POOLED_DATABASE_URL and DIRECT_DATABASE_URL:
    DATABASES["direct"] = _database_from_url(DIRECT_DATABASE_URL)
    DATABASES["direct"]["CONN_MAX_AGE"] = 0
    DATABASES["direct"]["TEST"] = {"MIRROR": "default"}
MIGRATION_DATABASE = "direct" if "direct" in DATABASES else "default"

# Сессии хранятся на сервере, в базе: после «Выйти» украденная cookie больше не работает,
# а ответ капчи не виден в браузере. Только в демо-режиме без базы (Vercel без DATABASE_URL)
# остаётся подписанная cookie, потому что у экземпляров функции нет общего хранилища.
if ON_VERCEL and not DATABASE_URL:
    SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
else:
    SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_AGE = 12 * 60 * 60  # 12 часов: учебный день, а не две недели

# Счётчик неудачных входов общий для всех экземпляров сервера: он лежит в базе.
# Иначе на Vercel каждый новый экземпляр начинал бы счёт с нуля.
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.db.DatabaseCache", "LOCATION": "adal_cache"}
    if DATABASE_URL else {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
}

AUTH_USER_MODEL = "accounts.User"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
     "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "accounts:login"

LANGUAGE_CODE = "ru"
LANGUAGES = [("kk", "Қазақша"), ("ru", "Русский"), ("en", "English")]
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = "Asia/Qyzylorda"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"
# Загруженные картинки хранятся в базе (см. files/models.py), а не в папке media/.
STORAGES = {
    "default": {"BACKEND": "files.storage.DatabaseStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
WHITENOISE_USE_FINDERS = True  # статика отдаётся прямо из static/ без collectstatic
# Стили и скрипты подключаются с номером версии (?v=27), поэтому их можно кэшировать надолго.
# Браузер держит файл сутки, а CDN Vercel — до следующего деплоя (деплой очищает его кэш):
# в начале экзамена сотни студентов получают статику с CDN, не запуская Python.
WHITENOISE_MAX_AGE = 24 * 60 * 60


def _static_headers(headers, path, url):
    headers["Cache-Control"] = f"public, max-age={WHITENOISE_MAX_AGE}, s-maxage=31536000"


WHITENOISE_ADD_HEADERS_FUNCTION = _static_headers

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = not DEBUG
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
if not DEBUG:
    # Браузер год ходит на сайт только по HTTPS, даже если набрать http://.
    SECURE_HSTS_SECONDS = 365 * 24 * 60 * 60
    SECURE_SSL_REDIRECT = ON_VERCEL

# Политика безопасности контента: скрипты, стили и шрифты только с сайта и двух CDN,
# страницу нельзя встроить в чужой сайт, формы отправляются только на Адал.
# Встроенные скрипты шаблонов пока разрешены ('unsafe-inline'), но внешний чужой
# скрипт браузер не загрузит, и украденные данные некуда отправить (connect-src 'self').
SECURE_CSP = {
    "default-src": ["'self'"],
    "script-src": ["'self'", "'unsafe-inline'", "https://cdn.jsdelivr.net"],
    "style-src": ["'self'", "'unsafe-inline'", "https://cdn.jsdelivr.net", "https://fonts.googleapis.com"],
    "font-src": ["'self'", "data:", "https://cdn.jsdelivr.net", "https://fonts.gstatic.com"],
    "img-src": ["'self'", "data:", "blob:"],
    "connect-src": ["'self'"],
    "frame-ancestors": ["'none'"],
    "form-action": ["'self'"],
    "base-uri": ["'self'"],
    "object-src": ["'none'"],
}
PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
