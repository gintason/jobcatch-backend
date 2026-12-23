"""Paid (₦5,000) artisan verification -> Verified Artisan badge."""
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.catalog.models import Category
from apps.payments.models import Payment
from apps.payments.services import confirm_payment
from apps.verification.models import ArtisanVerificationApplication

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def private_media(tmp_path, settings):
    settings.PRIVATE_MEDIA_ROOT = str(tmp_path / "private")


@pytest.fixture
def client():
    return APIClient()


@pytest.fixture
def artisan():
    return User.objects.create_user("art@x.com", "Str0ng!Pass9", full_name="Bola Ade",
                                    role="artisan", is_email_verified=True)


@pytest.fixture
def admin_user():
    return User.objects.create_superuser("admin@x.com", "Str0ng!Pass9", full_name="A",
                                         role="admin", is_staff=True)


def _fill(client, artisan):
    cat = Category.objects.create(name="Plumbing")
    client.force_authenticate(artisan)
    resp = client.patch("/api/v1/artisan-verification/", {
        "categories": [str(cat.id)], "years_experience": 6, "id_type": "nin",
        "id_number": "12345678901", "trade_credentials": "City & Guilds plumbing"},
        format="json")
    assert resp.status_code == 200, resp.json()
    resp = client.post("/api/v1/artisan-verification/documents/", {
        "doc_type": "government_id",
        "file": SimpleUploadedFile("id.pdf", b"%PDF-1.4", content_type="application/pdf")},
        format="multipart")
    assert resp.status_code == 201, resp.json()


def _register(client, artisan):
    """Pay the ₦5,000 registration fee (checkout + confirmed payment)."""
    client.force_authenticate(artisan)
    with patch("apps.payments.services.get_gateway") as gw:
        gw.return_value.initialize.return_value = {"authorization_url": "https://pay/reg"}
        resp = client.post("/api/v1/artisan-verification/register/", {}, format="json")
    assert resp.status_code == 201, resp.json()
    assert resp.json()["authorization_url"] == "https://pay/reg"
    payment = Payment.objects.get(purpose="verification")
    assert payment.amount == 5000
    confirm_payment(payment.reference, source="test", paid_amount=payment.amount)
    artisan.artisan_profile.refresh_from_db()
    return payment


def test_new_artisan_must_pay_before_details_documents_or_services(client, artisan):
    client.force_authenticate(artisan)
    me = client.get("/api/v1/artisan-verification/").json()
    assert me["is_registered"] is False
    for resp in (
        client.patch("/api/v1/artisan-verification/", {"years_experience": 3}, format="json"),
        client.post("/api/v1/artisan-verification/documents/", {
            "doc_type": "government_id",
            "file": SimpleUploadedFile("id.pdf", b"%PDF-1.4", content_type="application/pdf")}, format="multipart"),
        client.post("/api/v1/artisan-verification/submit/", {}, format="json"),
        client.post("/api/v1/services/", {"category": str(Category.objects.create(name="Tiling").id),
                                          "title": "Tiling", "description": "d", "base_price": "5000"}, format="json"),
    ):
        assert resp.status_code == 400 and resp.json().get("code") == "registration_fee_required", resp.json()


def test_registration_unlocks_details_and_is_paid_once(client, artisan):
    _register(client, artisan)
    assert artisan.artisan_profile.is_registered
    app = ArtisanVerificationApplication.objects.get()
    assert app.fee_paid and app.status == "draft"                 # paid, details not yet submitted
    assert client.post("/api/v1/artisan-verification/register/", {}, format="json").status_code == 400
    assert client.post("/api/v1/services/", {"category": str(Category.objects.create(name="Tiling").id),
                                             "title": "Tiling", "description": "d", "base_price": "5000"},
                       format="json").status_code == 201


def test_incomplete_application_cannot_submit(client, artisan):
    _register(client, artisan)
    resp = client.post("/api/v1/artisan-verification/submit/", {}, format="json")
    assert resp.status_code == 400
    assert "missing" in resp.json()


def test_fee_then_review_then_badge(client, artisan, admin_user):
    _register(client, artisan)
    _fill(client, artisan)
    data = client.post("/api/v1/artisan-verification/submit/", {}, format="json").json()
    assert data["status"] == "pending_review" and data["authorization_url"] is None   # no second charge
    assert Payment.objects.filter(purpose="verification").count() == 1
    app = ArtisanVerificationApplication.objects.get()

    client.force_authenticate(admin_user)
    assert client.get("/api/v1/admin/artisan-verifications/?status=pending_review").json()["count"] == 1
    assert client.post(f"/api/v1/admin/artisan-verifications/{app.id}/reject/", {},
                       format="json").status_code == 400          # reason required
    resp = client.post(f"/api/v1/admin/artisan-verifications/{app.id}/approve/", {}, format="json")
    assert resp.json()["status"] == "verified"
    artisan.artisan_profile.refresh_from_db()
    assert artisan.artisan_profile.is_work_verified is True


def test_resubmission_after_rejection_is_free(client, artisan, admin_user):
    _register(client, artisan)
    _fill(client, artisan)
    client.post("/api/v1/artisan-verification/submit/", {}, format="json")
    app = ArtisanVerificationApplication.objects.get()
    client.force_authenticate(admin_user)
    client.post(f"/api/v1/admin/artisan-verifications/{app.id}/reject/",
                {"note": "ID photo unreadable"}, format="json")
    client.force_authenticate(artisan)
    data = client.post("/api/v1/artisan-verification/submit/", {}, format="json").json()
    assert data["status"] == "pending_review" and data["authorization_url"] is None
    assert Payment.objects.filter(purpose="verification").count() == 1


@patch("apps.payments.services.get_gateway")
def test_existing_listed_artisan_is_waived_and_pays_only_for_the_badge(mock_gw, client, artisan):
    """Artisans listed before the fee keep working; the Verified badge still costs the fee at submit."""
    mock_gw.return_value.initialize.return_value = {"authorization_url": "https://pay/x"}
    profile = artisan.artisan_profile
    profile.registration_waived = True
    profile.save(update_fields=["registration_waived"])
    _fill(client, artisan)
    data = client.post("/api/v1/artisan-verification/submit/", {}, format="json").json()
    assert data["status"] == "awaiting_payment" and data["authorization_url"] == "https://pay/x"
    payment = Payment.objects.get(purpose="verification")
    confirm_payment(payment.reference, source="test", paid_amount=payment.amount)
    app = ArtisanVerificationApplication.objects.get()
    assert app.status == "pending_review" and app.fee_paid


def test_unregistered_artisans_are_not_listed_and_existing_ones_are_waived():
    from importlib import import_module

    from django.apps import apps as django_apps

    from apps.catalog.models import Service

    listed = User.objects.create_user("old@x.com", "Str0ng!Pass9", full_name="Old Timer", role="artisan")
    paid = User.objects.create_user("paid@x.com", "Str0ng!Pass9", full_name="Paid Up", role="artisan")
    fresh = User.objects.create_user("new@x.com", "Str0ng!Pass9", full_name="New Comer", role="artisan")
    cat = Category.objects.create(name="Painting")
    Service.objects.create(artisan=listed.artisan_profile, category=cat, title="Paint", description="d",
                           base_price=1000)
    from django.utils import timezone
    ArtisanVerificationApplication.objects.create(artisan=paid.artisan_profile, fee_paid_at=timezone.now())

    # Before the waiver step, nobody is registered, so nobody is listed.
    assert APIClient().get("/api/v1/public/artisans/").json()["count"] == 0

    import_module("apps.accounts.migrations.0015_waive_existing_artisans").forwards(django_apps, None)
    for u in (listed, paid, fresh):
        u.artisan_profile.refresh_from_db()
    assert listed.artisan_profile.registration_waived is True
    assert paid.artisan_profile.registration_paid_at is not None
    assert fresh.artisan_profile.is_registered is False
    names = [a["full_name"] for a in APIClient().get("/api/v1/public/artisans/").json()["results"]]
    assert names == ["Old Timer"]
