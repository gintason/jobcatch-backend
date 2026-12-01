"""
Real client IP behind Cloudflare.

Render serves the API through Cloudflare, which sets `CF-Connecting-IP` to the
visitor's address on every request (overwriting any value the visitor sent).
This middleware makes that the request's REMOTE_ADDR and drops
X-Forwarded-For, so DRF's throttles, session records and audit logs all see
the real visitor, and nobody can pose as many visitors by faking headers.
Requests without the header (local development, tests) fall back to the
NUM_PROXIES / X-Forwarded-For handling.
"""
import ipaddress

from django.conf import settings


class ClientIPMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        header = settings.TRUSTED_CLIENT_IP_HEADER
        if header:
            value = (request.META.get(header) or "").strip()
            try:
                ipaddress.ip_address(value)
            except ValueError:
                value = ""
            if value:
                request.META["REMOTE_ADDR"] = value
                request.META.pop("HTTP_X_FORWARDED_FOR", None)
        return self.get_response(request)
