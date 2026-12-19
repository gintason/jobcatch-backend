"""Security hardening, round 2 (Dec 2026): object-level checks, auth cookie, admin/docs, uploads, throttles."""
from datetime import timedelta

import pytest
from django.contrib.gis.geos import Point
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.bookings.models import Booking, BookingStatus
from apps.catalog.models import Category, Service
from apps.jobs.models import Application, ApplicationStatus, CV, Job

pytestmark = pytest.mark.django_db
PW = "Str0ng!Pass9"


@pytest.fixture(autouse=True)
def _clear():
    cache.clear()


def _user(email, role="customer", **kw):
    return User.objects.create_user(email, PW, full_name="T User", role=role, is_email_verified=True, **kw)


def _as(u):
    c = APIClient()
    c.force_authenticate(u)
    return c


# ------------------------------------------------------------------ IDOR / BOLA
def test_applicant_cannot_shortlist_or_hire_themselves():
    employer, seeker = _user("emp@x.com", "employer"), _user("seek@x.com", "job_seeker")
    job = Job.objects.create(employer=employer.employer_profile, title="Accountant", description="d", is_open=True)
    cv = CV.objects.create(seeker=seeker.job_seeker_profile, title="CV",
                           file=SimpleUploadedFile("cv.pdf", b"%PDF-1.4 x", content_type="application/pdf"))
    app = Application.objects.create(job=job, seeker=seeker.job_seeker_profile, cv=cv)
    # Every account has every profile: the applicant switches to employer mode first.
    assert _as(seeker).post("/api/v1/auth/switch-role/", {"role": "employer"}, format="json").status_code == 200
    seeker.refresh_from_db()
    for action in ("shortlist", "hire", "reject"):
        assert _as(seeker).post(f"/api/v1/applications/{app.id}/{action}/").status_code == 403
    app.refresh_from_db()
    assert app.status == ApplicationStatus.SUBMITTED
    assert _as(employer).post(f"/api/v1/applications/{app.id}/shortlist/").status_code == 200


def test_customer_cannot_accept_or_complete_their_own_booking():
    """Defence in depth: role checks already block this; the view now also checks the booking's artisan."""
    artisan, customer = _user("art@x.com", "artisan"), _user("cust@x.com", "customer")
    svc = Service.objects.create(artisan=artisan.artisan_profile, category=Category.objects.create(name="Plumbing"),
                                 title="Fix", description="d", base_price=5000)
    b = Booking.objects.create(customer=customer.customer_profile, artisan=svc.artisan, service=svc,
                               scheduled_for=timezone.now() + timedelta(days=1), location=Point(7.4, 9.0),
                               address="Abuja", agreed_price=5000, status=BookingStatus.PENDING)
    assert _as(customer).post(f"/api/v1/bookings/{b.id}/accept/").status_code == 403
    b.refresh_from_db()
    assert b.status == BookingStatus.PENDING
    assert _as(artisan).post(f"/api/v1/bookings/{b.id}/accept/").json()["status"] == "accepted"
    assert _as(customer).post(f"/api/v1/bookings/{b.id}/cancel/").status_code == 200    # either side may cancel


# ------------------------------------------------------------------ auth cookie (web)
def test_refresh_works_from_the_httponly_cookie_alone_and_logout_clears_it():
    _user("ada@x.com")
    c = APIClient()
    r = c.post("/api/v1/auth/login/", {"email": "ada@x.com", "password": PW}, format="json")
    cookie = r.cookies["jc_refresh"]
    assert cookie["httponly"] and cookie["samesite"] == "Strict" and cookie["path"] == "/api/v1/auth/"
    r2 = c.post("/api/v1/auth/token/refresh/", {}, format="json")          # no token in the body
    assert r2.status_code == 200 and r2.json()["access"]
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {r2.json()['access']}")
    out = c.post("/api/v1/auth/logout/", {}, format="json")
    assert out.status_code == 200 and out.cookies["jc_refresh"].value == ""
    assert APIClient().post("/api/v1/auth/token/refresh/", {}, format="json").status_code == 401


# ------------------------------------------------------------------ admin + docs
def test_django_admin_login_is_rate_limited():
    c = Client()
    for _ in range(10):
        c.post("/admin/login/", {"username": "boss@x.com", "password": "wrong"})
    assert c.post("/admin/login/", {"username": "boss@x.com", "password": "wrong"}).status_code == 429


def test_api_schema_is_admin_only_in_production():
    assert APIClient().get("/api/schema/").status_code in (401, 403)
    assert _as(_user("u@x.com")).get("/api/schema/").status_code == 403
    admin = _user("admin@x.com", "admin", is_staff=True)
    assert _as(admin).get("/api/schema/").status_code == 200


# ------------------------------------------------------------------ uploads
def test_uploaded_cvs_get_unguessable_names():
    seeker = _user("s2@x.com", "job_seeker")
    cv = CV.objects.create(seeker=seeker.job_seeker_profile, title="CV",
                           file=SimpleUploadedFile("my-cv.pdf", b"%PDF-1.4 x", content_type="application/pdf"))
    name = cv.file.name.split("/")[-1]
    assert cv.file.name.startswith("cvs/") and "my-cv" not in name and len(name) == 36    # 32 hex + ".pdf"


# ------------------------------------------------------------------ throttles
@override_settings(LLM_PROVIDER="mock")
def test_ai_chat_has_its_own_rate_limit(settings):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK,
                               "DEFAULT_THROTTLE_RATES": {**settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"], "ai": "2/min"}}
    from rest_framework.settings import api_settings
    api_settings.reload()
    from apps.accounts.throttles import AIThrottle
    AIThrottle.THROTTLE_RATES = api_settings.DEFAULT_THROTTLE_RATES
    try:
        c = _as(_user("chat@x.com"))
        codes = [c.post("/api/v1/ai/chat/", {"message": "hi"}, format="json").status_code for _ in range(3)]
        assert codes[-1] == 429, codes
    finally:
        from rest_framework.settings import api_settings as s
        s.reload()
        AIThrottle.THROTTLE_RATES = s.DEFAULT_THROTTLE_RATES
