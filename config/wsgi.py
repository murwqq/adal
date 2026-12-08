"""WSGI-точка входа: waitress/gunicorn используют `application`, Vercel — `app`."""
import os
import shutil
from pathlib import Path

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

USE_POSTGRES = bool(os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL"))

if os.environ.get("VERCEL") and not USE_POSTGRES:
    # Демо-режим без базы: файловая система Vercel только для чтения, кроме /tmp.
    # Копируем базу с демо-данными туда при холодном старте. Изменения живут,
    # пока жив экземпляр сервера.
    demo_db = Path(__file__).resolve().parent.parent / "deploy" / "demo.sqlite3"
    tmp_db = Path("/tmp/adal.sqlite3")
    if not tmp_db.exists():
        shutil.copy(demo_db, tmp_db)
    os.environ.setdefault("DJANGO_DB_PATH", str(tmp_db))

application = get_wsgi_application()
app = application

if os.environ.get("VERCEL") and USE_POSTGRES:
    # На Vercel нет шага сборки с доступом к базе, поэтому миграции и демо-данные
    # применяются при холодном старте. Блокировка не даёт двум экземплярам
    # делать это одновременно.
    from django.core.management import call_command
    from django.conf import settings
    from django.db import connections

    connection = connections[settings.MIGRATION_DATABASE]
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(20261120)")
        try:
            call_command("migrate", interactive=False, verbosity=0, database=settings.MIGRATION_DATABASE)
            # Таблица общего кэша (счётчик неудачных входов); если она есть, команда ничего не делает.
            call_command("createcachetable", verbosity=0, database=settings.MIGRATION_DATABASE)
            from accounts.models import User
            from exams.management.commands.seed_demo import secure_public_demo
            if not User.objects.exists():
                call_command("seed_demo", verbosity=0)
            else:
                # Демо-тест для проверки Адал Guard всегда должен быть открыт.
                from exams.management.commands.seed_demo import ensure_guard_exam
                ensure_guard_exam()
                # Журнал, расписание и деканат для демо-групп, если их ещё нет.
                from academics.demo import ensure_academic_demo
                ensure_academic_demo()
                # Дополнительные демо-студенты и преподаватели, если их ещё нет.
                from exams.management.commands.seed_demo import ensure_extra_users
                ensure_extra_users()
            secure_public_demo()
        finally:
            cursor.execute("SELECT pg_advisory_unlock(20261120)")
    connection.close()
