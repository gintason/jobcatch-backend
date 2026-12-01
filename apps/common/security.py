"""
Small security helpers shared by the auth and money endpoints.

client_ip()        the caller's IP, read the same way DRF's throttles read it
                   (right-hand end of X-Forwarded-For, NUM_PROXIES hops), so a
                   client-supplied X-Forwarded-For can't fake it.
FailureCounter     per-account brute-force limit in the cache, independent of
                   IP — a botnet guessing one account's password or OTP from
                   thousands of IPs is still stopped.
money_out_blocked  the post-password-reset hold on transfers.
"""
import hashlib

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from rest_framework.settings import api_settings


def client_ip(request):
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    remote = request.META.get("REMOTE_ADDR")
    proxies = api_settings.NUM_PROXIES
    if not xff or not proxies:
        return remote
    addrs = [a.strip() for a in xff.split(",") if a.strip()]
    return addrs[-min(proxies, len(addrs))] if addrs else remote


class FailureCounter:
    """Count failures for one subject (e.g. an email address) in a time window."""

    def __init__(self, scope, subject, *, limit, window_seconds):
        digest = hashlib.sha256(str(subject).strip().lower().encode()).hexdigest()[:32]
        self.key = f"fail:{scope}:{digest}"
        self.limit, self.window = limit, window_seconds

    def blocked(self):
        return self.limit > 0 and (cache.get(self.key) or 0) >= self.limit

    def fail(self):
        if cache.add(self.key, 1, self.window):
            return 1
        try:
            return cache.incr(self.key)
        except ValueError:            # expired between add() and incr()
            cache.set(self.key, 1, self.window)
            return 1

    def reset(self):
        cache.delete(self.key)


def start_security_hold(user):
    """Block money leaving the wallet for SECURITY_HOLD_HOURS (password reset etc.)."""
    hours = settings.SECURITY_HOLD_HOURS
    if hours <= 0:
        return
    until = timezone.now() + timezone.timedelta(hours=hours)
    type(user).objects.filter(pk=user.pk).update(money_out_hold_until=until)
    user.money_out_hold_until = until


def money_out_blocked_until(user):
    until = getattr(user, "money_out_hold_until", None)
    if until and until > timezone.now():
        return until
    return None
