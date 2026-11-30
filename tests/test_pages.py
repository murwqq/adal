"""Публичные страницы: главная для гостей, заявка на пилот, справка, SEO."""
from django.urls import reverse

from exams.models import PilotRequest

from .conftest import PASSWORD

PILOT = {"name": "Айгуль Сапарова", "role": "Заведующая кафедрой", "organization": "Колледж",
         "email": "head@example.kz", "phone": "", "students": "120", "message": ""}


def test_logged_in_user_gets_dashboard_not_landing(client, student):
    assert client.login(iin=student.iin, password=PASSWORD)
    r = client.get("/")
    assert "pages/landing.html" not in [t.name for t in r.templates]


def test_public_pages_open_without_login(client, db):
    for name in ("pages:help", "pages:pilot", "pages:pilot_thanks", "exams:guard"):
        assert client.get(reverse(name)).status_code == 200, name


def test_pilot_request_saved(client, db):
    r = client.post(reverse("pages:pilot"), PILOT)
    assert r.status_code == 302 and r.url == reverse("pages:pilot_thanks")
    assert PilotRequest.objects.get().organization == "Колледж"


def test_pilot_honeypot_and_limit(client, db):
    client.post(reverse("pages:pilot"), {**PILOT, "website": "http://spam"})
    assert not PilotRequest.objects.exists()
    for _ in range(5):
        client.post(reverse("pages:pilot"), PILOT)
    assert PilotRequest.objects.count() == 3


def test_pilot_requires_contacts(client, db):
    r = client.post(reverse("pages:pilot"), {**PILOT, "email": "не почта"})
    assert r.status_code == 200 and not PilotRequest.objects.exists()


def test_seo_lists_public_pages(client, db):
    sitemap = client.get("/sitemap.xml").content.decode()
    assert "/help/" in sitemap and "/pilot/" in sitemap and "/guard/" in sitemap
    robots = client.get("/robots.txt").content.decode()
    assert "Allow: /help/" in robots and "Disallow: /" in robots
    home = client.get("/").content.decode()
    assert 'name="robots" content="index, follow"' in home and "application/ld+json" in home
