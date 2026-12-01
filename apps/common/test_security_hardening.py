"""
Regression tests for the December 2026 security audit: payment currency/amount
checks, transfer race conditions, PIN brute force, post-reset hold,
idempotency keys, per-account login/OTP limits, IP spoofing, delivery-code
guessing and VTU.ng requery/webhook flooding.
"""
import threading
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.db import connection
from django.test import RequestFactory, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import OTP, OTPPurpose, User
from apps.billing.models import BillOrder, TxnKind, TxnSource, Wallet, WalletTransaction
from apps.billing.services import _post
from apps.billing.tests import FakeVTU, _created
from apps.billing.vtu import VTUClient
from apps.common.security import client_ip
from apps.payments.models import Payment, PaymentPurpose, PaymentStatus
from apps.payments.services import confirm_payment
from apps.transfers.models import TransferPin, WalletTransfer

PW = "Str0ng!Pass9"
LIVE_VTU = dict(VTU_API_KEY="vtu_sk_live_test", VTU_BASE_URL="https://api.vtu.ng/v1", VTU_WEBHOOK_TOKEN="hooktoken")


@pytest.fixture(autouse=True)
def _clear():
    cache.clear()


def _user(email="ada@example.com", amount=0, **kw):
    u = User.objects.create_user(email, PW, full_name="Ada Obi", is_email_verified=True, **kw)
    if amount:
        _post(u, kind=TxnKind.CREDIT, source=TxnSource.ADJUSTMENT, amount=amount, reference=f"seed:{email}:{amount}",
              description="seed")
    return u


def _client(u=None, **headers):
    c = APIClient(**headers)
    if u:
        c.force_authenticate(u)
    return c


def _pin(u, pin="2468"):
    assert _client(u).post("/api/v1/transfers/pin/", {"pin": pin, "password": PW}, format="json").status_code == 200


def _topup_payment(user, amount="5000"):
    return Payment.objects.create(payer=user, purpose=PaymentPurpose.WALLET_TOPUP, gateway="paystack",
                                  reference=f"JC-{user.pk.hex[:10]}", amount=Decimal(amount),
                                  status=PaymentStatus.INITIATED)


def _balance(u):
    return Wallet.objects.get(user=u).balance


# ------------------------------------------------------------------ payments
@pytest.mark.django_db
def test_payment_in_another_currency_is_not_credited():
    u = _user()
    p = _topup_payment(u)
    confirm_payment(p.reference, source="webhook:paystack", paid_amount=Decimal("5000"), currency="GHS")
    p.refresh_from_db()
    assert p.status == PaymentStatus.FAILED and "currency" in p.failure_reason
    assert not WalletTransaction.objects.filter(wallet__user=u, source=TxnSource.TOPUP).exists()


@pytest.mark.django_db
def test_payment_without_reported_amount_is_not_credited():
    u = _user()
    p = _topup_payment(u)
    confirm_payment(p.reference, source="webhook:paystack", paid_amount=None, currency="NGN")
    p.refresh_from_db()
    assert p.status == PaymentStatus.FAILED and p.fulfilled_at is None


@pytest.mark.django_db
def test_correct_naira_payment_is_credited_exactly_once():
    u = _user()
    p = _topup_payment(u)
    for _ in range(3):                                # webhook, redirect and reconcile all race
        confirm_payment(p.reference, source="webhook", paid_amount=Decimal("5000"), currency="NGN")
    assert _balance(u) == Decimal("5000.00")


@pytest.mark.django_db
def test_flutterwave_verify_rejects_a_transaction_for_another_reference():
    from apps.payments.gateways import FlutterwaveGateway

    resp = {"status": "success", "data": {"status": "successful", "amount": 5000, "currency": "NGN",
                                          "tx_ref": "SOMEONE-ELSES"}}
    with patch("apps.payments.gateways._get_json", return_value=resp):
        assert FlutterwaveGateway().verify("JC-MINE")["status"] == "failed"


# ------------------------------------------------------------------ transfers: races
def _parallel(n, fn):
    results, barrier = [], threading.Barrier(n)

    def run():
        try:
            barrier.wait()
            results.append(fn())
        finally:
            connection.close()

    threads = [threading.Thread(target=run) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


@pytest.mark.django_db(transaction=True)
def test_parallel_transfers_cannot_bypass_the_card_topup_hold():
    """₦1,000 is transferable; ₦5,000 is a fresh card top-up on hold. Firing many
    transfers at once must still only let ₦1,000 out."""
    ada, bayo = _user(amount=1000), _user("bayo@example.com")
    _post(ada, kind=TxnKind.CREDIT, source=TxnSource.TOPUP, amount=5000, reference="topup:fresh", description="card")
    _pin(ada)

    def send():
        return _client(ada).post("/api/v1/transfers/wallet/", {"to": bayo.email, "amount": "1000", "pin": "2468"},
                                 format="json").status_code

    codes = _parallel(6, send)
    assert codes.count(201) == 1, codes
    assert _balance(bayo) == Decimal("1000.00") and _balance(ada) == Decimal("5000.00")


@pytest.mark.django_db(transaction=True)
@override_settings(TRANSFER_DAILY_LIMIT="2000", TRANSFER_TOPUP_HOLD_HOURS=0)
def test_parallel_transfers_cannot_exceed_the_daily_limit():
    ada, bayo = _user(amount=50000), _user("bayo@example.com")
    _pin(ada)

    def send():
        return _client(ada).post("/api/v1/transfers/wallet/", {"to": bayo.email, "amount": "1000", "pin": "2468"},
                                 format="json").status_code

    codes = _parallel(6, send)
    assert codes.count(201) == 2, codes
    assert WalletTransfer.objects.filter(sender=ada).count() == 2


@pytest.mark.django_db(transaction=True)
def test_parallel_wrong_pins_are_each_counted():
    ada, bayo = _user(amount=5000), _user("bayo@example.com")
    _pin(ada)

    def guess():
        return _client(ada).post("/api/v1/transfers/wallet/", {"to": bayo.email, "amount": "100", "pin": "9753"},
                                 format="json").json()

    _parallel(8, guess)
    rec = TransferPin.objects.get(user=ada)
    assert rec.locked_until and rec.locked_until > timezone.now()      # 5+ wrong guesses → locked
    r = _client(ada).post("/api/v1/transfers/wallet/", {"to": bayo.email, "amount": "100", "pin": "2468"},
                          format="json")
    assert r.status_code == 400 and "Too many wrong PINs" in str(r.json())


# ------------------------------------------------------------------ account takeover
@pytest.mark.django_db
def test_password_reset_pauses_transfers_but_not_bills():
    ada, bayo = _user(amount=5000), _user("bayo@example.com")
    _pin(ada)
    otp, code = OTP.issue(ada, OTPPurpose.PASSWORD_RESET, 6, 10)
    r = APIClient().post("/api/v1/auth/password-reset/confirm/", {"email": ada.email, "code": code,
                                                                  "new_password": "An0ther!Pass77"}, format="json")
    assert r.status_code == 200, r.json()
    ada.refresh_from_db()
    r = _client(ada).post("/api/v1/transfers/wallet/", {"to": bayo.email, "amount": "500", "pin": "2468"},
                          format="json")
    assert r.status_code == 400 and r.json()["code"] == "security_hold"
    assert _client(ada).get("/api/v1/transfers/overview/").json()["security_hold_until"]
    with patch.object(VTUClient, "_raw", FakeVTU({"POST /bills/airtime": _created("completed")})), \
            override_settings(**LIVE_VTU):
        r = _client(ada).post("/api/v1/billing/orders/", {"service": "airtime", "provider": "mtn",
                                                          "customer_id": "08031234567", "amount": "500",
                                                          "payment_method": "wallet"}, format="json")
    assert r.status_code == 201
    User.objects.filter(pk=ada.pk).update(money_out_hold_until=timezone.now() - timedelta(minutes=1))
    r = _client(ada).post("/api/v1/transfers/wallet/", {"to": bayo.email, "amount": "500", "pin": "2468"},
                          format="json")
    assert r.status_code == 201


@pytest.mark.django_db
def test_pin_reset_with_password_starts_hold_but_pin_change_does_not():
    ada = _user(amount=5000)
    _pin(ada)
    c = _client(ada)
    assert c.post("/api/v1/transfers/pin/", {"pin": "1357", "current_pin": "2468"}, format="json").status_code == 200
    ada.refresh_from_db()
    assert ada.money_out_hold_until is None
    assert c.post("/api/v1/transfers/pin/", {"pin": "8642", "password": PW}, format="json").status_code == 200
    ada.refresh_from_db()
    assert ada.money_out_hold_until and ada.money_out_hold_until > timezone.now()


@pytest.mark.django_db
@override_settings(LOGIN_FAILURES_PER_ACCOUNT=5)
def test_login_failures_are_limited_per_account_even_from_many_ips():
    _user()
    for i in range(5):
        c = APIClient(HTTP_X_FORWARDED_FOR=f"10.0.{i}.1", REMOTE_ADDR=f"192.0.2.{i}")
        assert c.post("/api/v1/auth/login/", {"email": "ada@example.com", "password": "wrong"},
                      format="json").status_code == 401
    r = APIClient(REMOTE_ADDR="192.0.2.99").post("/api/v1/auth/login/", {"email": "ada@example.com", "password": PW},
                                                 format="json")
    assert r.status_code == 429


@pytest.mark.django_db
@override_settings(OTP_FAILURES_PER_ACCOUNT=3)
def test_reset_code_guessing_is_limited_per_account_across_new_codes():
    ada = _user()
    for i in range(3):
        OTP.issue(ada, OTPPurpose.PASSWORD_RESET, 6, 10)          # attacker asks for fresh codes
        r = APIClient(REMOTE_ADDR=f"192.0.2.{i}").post("/api/v1/auth/password-reset/confirm/", {
            "email": ada.email, "code": "000000", "new_password": "An0ther!Pass77"}, format="json")
        assert r.status_code == 400
    _, code = OTP.issue(ada, OTPPurpose.PASSWORD_RESET, 6, 10)
    r = APIClient().post("/api/v1/auth/password-reset/confirm/", {"email": ada.email, "code": code,
                                                                  "new_password": "An0ther!Pass77"}, format="json")
    assert r.status_code == 429


def test_spoofed_forwarded_for_does_not_change_the_client_ip():
    rf = RequestFactory()
    real = rf.get("/", HTTP_X_FORWARDED_FOR="1.2.3.4, 41.58.10.20", REMOTE_ADDR="10.0.0.1")
    assert client_ip(real) == "41.58.10.20"         # Render appends the real address last


# ------------------------------------------------------------------ idempotency
@pytest.mark.django_db
@override_settings(**LIVE_VTU)
def test_retried_purchase_with_same_key_is_charged_once():
    u = _user(amount=2000)
    body = {"service": "airtime", "provider": "mtn", "customer_id": "08031234567", "amount": "500",
            "payment_method": "wallet"}
    fake = FakeVTU({"POST /bills/airtime": _created("completed")})
    with patch.object(VTUClient, "_raw", fake):
        c = _client(u)
        first = c.post("/api/v1/billing/orders/", body, format="json", HTTP_IDEMPOTENCY_KEY="tap-123456789")
        again = c.post("/api/v1/billing/orders/", body, format="json", HTTP_IDEMPOTENCY_KEY="tap-123456789")
        other = c.post("/api/v1/billing/orders/", {**body, "amount": "1000"}, format="json",
                       HTTP_IDEMPOTENCY_KEY="tap-123456789")
    assert first.status_code == again.status_code == 201
    assert again["Idempotent-Replayed"] == "true" and again.json()["id"] == first.json()["id"]
    assert other.status_code == 422
    assert BillOrder.objects.count() == 1 and _balance(u) == Decimal("1500.00")


@pytest.mark.django_db
def test_rejected_request_frees_its_key():
    ada, bayo = _user(amount=100), _user("bayo@example.com")
    _pin(ada)
    c = _client(ada)
    body = {"to": bayo.email, "amount": "500", "pin": "2468"}
    assert c.post("/api/v1/transfers/wallet/", body, format="json",
                  HTTP_IDEMPOTENCY_KEY="send-abcdefgh").status_code == 400        # not enough money yet
    _post(ada, kind=TxnKind.CREDIT, source=TxnSource.ADJUSTMENT, amount=1000, reference="seed:more", description="x")
    assert c.post("/api/v1/transfers/wallet/", body, format="json",
                  HTTP_IDEMPOTENCY_KEY="send-abcdefgh").status_code == 201


@pytest.mark.django_db
@override_settings(IDEMPOTENCY_KEY_REQUIRED=True)
def test_key_can_be_made_mandatory():
    u = _user(amount=1000)
    r = _client(u).post("/api/v1/billing/wallet/fund/", {"amount": "5000"}, format="json")
    assert r.status_code == 400 and r.json()["code"] == "idempotency_key_required"


# ------------------------------------------------------------------ VTU.ng flooding
@pytest.mark.django_db
@override_settings(**LIVE_VTU)
def test_requery_button_is_rate_limited_per_order():
    u = _user(amount=2000)
    with patch.object(VTUClient, "_raw", FakeVTU({"POST /bills/airtime": _created("processing")})):
        oid = _client(u).post("/api/v1/billing/orders/", {"service": "airtime", "provider": "mtn",
                                                          "customer_id": "08031234567", "amount": "500",
                                                          "payment_method": "wallet"}, format="json").json()["id"]
    lookups = FakeVTU({})
    with patch.object(VTUClient, "_raw", lookups):
        for _ in range(5):
            assert _client(u).post(f"/api/v1/billing/orders/{oid}/requery/").status_code == 200
    assert len(lookups.calls) == 1


@pytest.mark.django_db
@override_settings(**LIVE_VTU)
def test_replayed_webhooks_trigger_one_lookup():
    import json

    u = _user(amount=2000)
    with patch.object(VTUClient, "_raw", FakeVTU({"POST /bills/airtime": _created("processing")})):
        _client(u).post("/api/v1/billing/orders/", {"service": "airtime", "provider": "mtn",
                                                    "customer_id": "08031234567", "amount": "500",
                                                    "payment_method": "wallet"}, format="json")
    event = {"id": "evt", "event": "transaction.failed", "livemode": True,
             "data": {"reference": "BILL202611120830A1", "status": "failed"}}
    lookups = FakeVTU({})
    with patch.object(VTUClient, "_raw", lookups):
        for _ in range(10):
            APIClient().post("/api/v1/billing/webhook/vtu/hooktoken/", data=json.dumps(event),
                             content_type="application/json")
    assert len(lookups.calls) == 1
    assert _balance(u) == Decimal("1500.00")          # a webhook alone never refunds


# ------------------------------------------------------------------ dispatch
@pytest.mark.django_db
def test_delivery_code_locks_after_five_wrong_tries():
    from rest_framework.exceptions import ValidationError

    from apps.dispatch import services
    from apps.dispatch.models import DeliveryStatus

    class D:                     # only .pk is read before the lock
        pk = "11111111-1111-1111-1111-111111111111"

    for _ in range(5):
        with patch.object(services, "_locked", return_value=type("X", (), {
                "rider_id": 1, "status": DeliveryStatus.IN_TRANSIT, "delivery_code": "4821"})()):
            with pytest.raises(ValidationError):
                services.deliver(D(), type("R", (), {"id": 1})(), "0000")
    with pytest.raises(ValidationError, match="Too many wrong codes"):
        services.deliver(D(), type("R", (), {"id": 1})(), "4821")


@override_settings(CORS_ALLOWED_ORIGINS=["https://jobcatchonline.com"])
def test_website_may_send_the_idempotency_key_header(client):
    r = client.options("/api/v1/billing/orders/", HTTP_ORIGIN="https://jobcatchonline.com",
                       HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
                       HTTP_ACCESS_CONTROL_REQUEST_HEADERS="authorization, content-type, idempotency-key")
    assert "idempotency-key" in r["Access-Control-Allow-Headers"].lower()


@pytest.mark.django_db
def test_cloudflare_visitor_ip_is_used_and_forged_headers_ignored():
    """Behind Cloudflare the throttle key is CF-Connecting-IP, whatever X-Forwarded-For says."""
    _user()
    for i in range(12):                                   # login throttle is 10/min per IP
        r = APIClient(HTTP_CF_CONNECTING_IP="41.58.10.20", HTTP_X_FORWARDED_FOR=f"10.9.{i}.1, 172.71.146.86",
                      REMOTE_ADDR="10.0.0.1").post("/api/v1/auth/login/", {"email": f"x{i}@example.com",
                                                                            "password": "wrong"}, format="json")
    assert r.status_code == 429
    other = APIClient(HTTP_CF_CONNECTING_IP="102.89.1.7", REMOTE_ADDR="10.0.0.1").post(
        "/api/v1/auth/login/", {"email": "y@example.com", "password": "wrong"}, format="json")
    assert other.status_code == 401                        # a different visitor isn't throttled
