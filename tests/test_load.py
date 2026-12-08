"""Нагрузка от многих студентов: запросы к базе не растут с числом студентов,
а один клиент не может завалить сервер запросами."""
import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.models import User
from config import settings as project_settings
from exams import services
from exams.models import Violation
from tests.conftest import PASSWORD, _iin


def _students(n, start=0):
    return [User.objects.create_user(_iin(f"0501{10 + k:02d}1"), PASSWORD, first_name="Студент",
                                     last_name=f"Номер{k}", group="ИС-21") for k in range(start, start + n)]


def _monitor_queries(client, exam):
    with CaptureQueriesContext(connection) as ctx:
        data = client.get(reverse("exams:exam_monitor_data", args=[exam.pk])).json()
    return len(ctx.captured_queries), data


def test_monitor_queries_do_not_grow_with_students(client, teacher, exam):
    client.login(iin=teacher.iin, password=PASSWORD)
    for k, s in enumerate(_students(2)):
        a = services.start_attempt(exam, s, session_key=f"s{k}", ip=None)
        services.register_violation(a, Violation.Kind.TAB_HIDDEN)
    few, _ = _monitor_queries(client, exam)
    for k, s in enumerate(_students(10, start=2)):
        a = services.start_attempt(exam, s, session_key=f"t{k}", ip=None)
        services.register_violation(a, Violation.Kind.TAB_HIDDEN, detail="alt+tab")
        Violation.objects.create(attempt=a, kind=Violation.Kind.AI_EXTENSION, counted=False)
    many, data = _monitor_queries(client, exam)
    assert many == few
    assert len(data["rows"]) == 12
    noted = [r for r in data["rows"] if r["notes"] == 1]
    assert len(noted) == 10
    assert all(r["violations"] == 1 and r["answered"] == 0 and r["last_violation"] for r in noted)
    assert {r["notes"] for r in data["rows"]} == {0, 1}


def test_rate_limit_blocks_flood_for_one_user_only(client, student, other_student, settings):
    settings.RATE_LIMITS = {"user": 5, "anon": 100}
    client.login(iin=student.iin, password=PASSWORD)
    codes = [client.get("/").status_code for _ in range(7)]
    assert 429 not in codes[:5] and codes[5] == 429
    blocked = client.get("/", HTTP_ACCEPT="application/json")
    assert blocked.status_code == 429 and blocked["Retry-After"] == "60"
    assert blocked.json()["ok"] is False
    other = type(client)()
    other.login(iin=other_student.iin, password=PASSWORD)
    assert other.get("/").status_code != 429


@pytest.mark.parametrize("env,default_pooled,direct", [
    ({"DATABASE_URL": "postgres://u:p@ep-x-pooler.neon.tech/db",
      "DATABASE_URL_UNPOOLED": "postgres://u:p@ep-x.neon.tech/db"}, True, True),
    ({"DATABASE_URL": "postgres://u:p@ep-x.neon.tech/db"}, False, False),
])
def test_database_prefers_pool_and_migrates_directly(monkeypatch, env, default_pooled, direct):
    for k in ("DATABASE_URL", "POSTGRES_URL", "DATABASE_URL_UNPOOLED", "POSTGRES_URL_NON_POOLING"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    import importlib
    fresh = importlib.reload(project_settings)
    try:
        default = fresh.DATABASES["default"]
        assert ("-pooler" in default["HOST"]) is default_pooled
        assert default["DISABLE_SERVER_SIDE_CURSORS"] is default_pooled
        assert default["CONN_MAX_AGE"] == 60 and default["CONN_HEALTH_CHECKS"] is True
        assert ("direct" in fresh.DATABASES) is direct
        assert fresh.MIGRATION_DATABASE == ("direct" if direct else "default")
    finally:
        monkeypatch.undo()
        importlib.reload(project_settings)
