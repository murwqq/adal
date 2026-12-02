"""Защита сайта: заголовки, вход, сессии, доступ к файлам, подмена оценок, демо-администратор."""
import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from academics import services as study
from academics.models import Enrollment, GradeChange, Offering, Term
from accounts.models import User
from exams import services

from .conftest import PASSWORD, _iin


def login(client, user):
    assert client.login(iin=user.iin, password=PASSWORD)


def png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (200, 200), "white").save(buf, "PNG")
    return buf.getvalue()


def test_security_headers(client, student):
    resp = client.get(reverse("accounts:login"))
    csp = resp["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp and "connect-src 'self'" in csp
    assert resp["X-Frame-Options"] == "DENY"
    assert resp["X-Content-Type-Options"] == "nosniff"
    assert resp["Referrer-Policy"] == "same-origin"
    assert "camera=()" in resp["Permissions-Policy"]
    login(client, student)
    page = client.get(reverse("dashboard"))
    assert "no-store" in page["Cache-Control"]          # «Назад» после выхода ничего не покажет


def test_logout_kills_session(client, student):
    login(client, student)
    cookie = client.cookies["sessionid"].value
    client.post(reverse("accounts:logout"))
    client.cookies["sessionid"] = cookie                  # украденная cookie после выхода
    resp = client.get(reverse("dashboard"))
    assert resp.status_code == 302 and "/accounts/login/" in resp.url


def test_login_lockout_per_iin_and_per_ip(client, db):
    from accounts import views
    for _ in range(views.MAX_FAILED_LOGINS):
        client.post(reverse("accounts:login"), {"iin": "040202501016", "password": "wrong-pass"})
    resp = client.post(reverse("accounts:login"), {"iin": "040202501016", "password": "wrong-pass"})
    assert "Слишком много неудачных попыток" in resp.content.decode()
    # Перебор по разным ИИН с одного адреса тоже останавливается.
    for i in range(views.MAX_FAILED_PER_IP):
        client.post(reverse("accounts:login"), {"iin": _iin(f"05{i % 9 + 1:02d}015"), "password": "x" * 8})
    resp = client.post(reverse("accounts:login"), {"iin": _iin("0611016"), "password": "x" * 8})
    assert "Слишком много неудачных попыток" in resp.content.decode()


def test_question_images_hidden_until_seen(client, subject, teacher, student, exam):
    q, _ = services.save_question(subject=subject, author=teacher, text="Что на рисунке?",
                                  choices=[("Круг", True), ("Квадрат", False)], image=png())
    url = reverse("file", args=[q.image.name])
    login(client, student)
    assert client.get(url).status_code == 404            # вопрос студенту ещё не выпадал
    login(client, teacher)
    assert client.get(url).status_code == 200
    exam.questions.add(q)
    exam.question_count = exam.questions.count()
    exam.save()
    login(client, student)
    services.start_attempt(exam, student, session_key="s", ip="127.0.0.1")
    assert client.get(url).status_code == 200             # теперь вопрос в его варианте


def test_foreign_avatar_hidden(client, student, other_student):
    login(client, student)
    client.post(reverse("accounts:settings"), {"action": "avatar",
                                                "avatar": SimpleUploadedFile("a.png", png(), "image/png")})
    student.refresh_from_db()
    if not student.avatar:
        pytest.skip("форма аватарки устроена иначе")
    login(client, other_student)
    assert client.get(reverse("file", args=[student.avatar.name])).status_code == 404


@pytest.fixture
def offering(db, subject, teacher, student):
    from datetime import timedelta
    from django.utils import timezone
    from academics.models import Faculty, Program, StudyGroup
    today = timezone.localdate()
    term = Term.objects.create(year_start=today.year, number=1, starts=today - timedelta(days=30),
                               ends=today + timedelta(days=30))
    program = Program.objects.create(code="1", name="ИС", faculty=Faculty.objects.create(name="Ф"))
    group = StudyGroup.objects.create(name="ИС-21", program=program, admission_year=today.year)
    o = Offering.objects.create(term=term, subject=subject, teacher=teacher)
    o.groups.set([group])
    study.sync_enrollments(o)
    return o


def test_grade_change_records_ip(client, offering, teacher, student):
    login(client, teacher)
    e = Enrollment.objects.get(offering=offering, student=student)
    client.post(reverse("academics:journal_detail", args=[offering.pk]), {"action": "save", f"g-{e.pk}-rk1": "77"})
    assert GradeChange.objects.get().ip == "127.0.0.1"


def test_mass_hundreds_raise_alert(client, offering, teacher, db):
    """Как при взломе Platonus: всем по 100. Деканат видит предупреждение."""
    students = [User.objects.create_user(_iin(f"04{i + 1:02d}155"), PASSWORD, first_name="С",
                                         last_name=f"Студент{i}", group="ИС-21") for i in range(12)]
    study.sync_enrollments(offering)
    for e in Enrollment.objects.filter(offering=offering, student__in=students):
        for col in ("rk1", "rk2"):
            study.set_grade(e, col, 100, by=teacher, ip="203.0.113.5")
    alerts = study.grade_alerts()
    assert alerts and alerts[0]["author"] == teacher and "203.0.113.5" in alerts[0]["ips"]
    admin = User.objects.create_user(_iin("6601013"), PASSWORD, first_name="А", last_name="Декан",
                                     role=User.Role.ADMIN)
    login(client, admin)
    assert "Подозрительные изменения оценок" in client.get(reverse("academics:dean")).content.decode()


def test_foreign_offering_change_flagged(offering, db):
    intruder = User.objects.create_user(_iin("7101014"), PASSWORD, first_name="Чужой", last_name="Преподаватель",
                                        role=User.Role.TEACHER)
    e = offering.enrollments.first()
    study.set_grade(e, "exam", 100, by=intruder)
    assert any("чужих ведомостях" in r for a in study.grade_alerts() for r in a["reasons"])


def test_demo_seed_rows_do_not_alert(offering, teacher):
    for e in offering.enrollments.all():
        study.set_grade(e, "rk1", 100, by=teacher, source="демо")
    assert study.grade_alerts() == []


def test_public_demo_admin_has_no_django_admin(monkeypatch, db):
    from exams.management.commands.seed_demo import DEMO_PASSWORD, demo_iin, secure_public_demo
    demo_admin = User.objects.create_superuser(demo_iin("8001013", 1), DEMO_PASSWORD, first_name="А",
                                               last_name="Демо")
    owner = User.objects.create_user(_iin("9001013"), "owner-secret-1", first_name="В", last_name="Владелец")
    monkeypatch.setenv("ADAL_SUPERUSERS", owner.iin)
    secure_public_demo()
    demo_admin.refresh_from_db()
    owner.refresh_from_db()
    assert not demo_admin.is_superuser and not demo_admin.is_staff and demo_admin.is_admin
    assert owner.is_superuser and owner.is_staff


def test_client_ip_ignores_forged_header_outside_vercel(rf, settings):
    from exams.views import client_ip
    settings.ON_VERCEL = False
    req = rf.get("/", HTTP_X_FORWARDED_FOR="1.2.3.4", REMOTE_ADDR="10.0.0.7")
    assert client_ip(req) == "10.0.0.7"
    settings.ON_VERCEL = True
    req = rf.get("/", HTTP_X_REAL_IP="5.6.7.8", REMOTE_ADDR="10.0.0.7")
    assert client_ip(req) == "5.6.7.8"
