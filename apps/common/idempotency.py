"""
Idempotency keys for endpoints that move money.

A client sends `Idempotency-Key: <random id>` with a purchase / transfer /
top-up. The first request with that key runs; any repeat of it (a network
retry, a double-tapped button that reuses the key) gets the first response
back instead of paying twice. Reusing a key for a *different* request is
refused, and a repeat that arrives while the first is still running gets 409.

The key is optional unless settings.IDEMPOTENCY_KEY_REQUIRED is True (turn it
on once every app version in use sends it).
"""
import hashlib
import json
import re
from functools import wraps

from django.conf import settings
from django.db import IntegrityError, transaction
from rest_framework import status
from rest_framework.response import Response

from .models import IdempotencyRecord

KEY_RE = re.compile(r"[A-Za-z0-9_.:-]{8,80}")


def _fingerprint(request):
    data = request.data
    items = {}
    keys = data.keys() if hasattr(data, "keys") else []
    for k in sorted(keys):
        values = data.getlist(k) if hasattr(data, "getlist") else [data[k]]
        items[k] = [v if isinstance(v, (str, int, float, bool, type(None), list, dict))
                    else f"<file:{getattr(v, 'name', '')}:{getattr(v, 'size', '')}>" for v in values]
    raw = json.dumps({"path": request.path, "data": items}, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def idempotent(scope):
    """Decorate an APIView/ViewSet handler: `def post(self, request, ...)`."""

    def decorator(handler):
        @wraps(handler)
        def wrapper(self, request, *args, **kwargs):
            key = (request.headers.get("Idempotency-Key") or "").strip()
            if not key:
                if settings.IDEMPOTENCY_KEY_REQUIRED:
                    return Response({"detail": "Please update the app and try again.",
                                     "code": "idempotency_key_required"}, status=status.HTTP_400_BAD_REQUEST)
                return handler(self, request, *args, **kwargs)
            if not KEY_RE.fullmatch(key):
                return Response({"detail": "Invalid Idempotency-Key.", "code": "idempotency_key_invalid"},
                                status=status.HTTP_400_BAD_REQUEST)
            fingerprint = _fingerprint(request)
            try:
                with transaction.atomic():
                    record = IdempotencyRecord.objects.create(user=request.user, scope=scope, key=key,
                                                              request_hash=fingerprint)
            except IntegrityError:
                record = IdempotencyRecord.objects.filter(user=request.user, scope=scope, key=key).first()
                if record is None:      # deleted after a failure in between: treat as new
                    return wrapper(self, request, *args, **kwargs)
                if record.request_hash != fingerprint:
                    return Response({"detail": "This request key was already used for a different request.",
                                     "code": "idempotency_key_reused"},
                                    status=status.HTTP_422_UNPROCESSABLE_ENTITY)
                if record.status_code is None:
                    return Response({"detail": "This payment is already being processed.",
                                     "code": "idempotency_in_progress"}, status=status.HTTP_409_CONFLICT)
                resp = Response(record.response, status=record.status_code)
                resp["Idempotent-Replayed"] = "true"
                return resp
            try:
                resp = handler(self, request, *args, **kwargs)
            except Exception:
                # Nothing was committed for a rejected request (validation errors,
                # insufficient funds…), so the same key may be used to try again.
                IdempotencyRecord.objects.filter(pk=record.pk).delete()
                raise
            if resp.status_code >= 500 or getattr(resp, "data", None) is None:
                IdempotencyRecord.objects.filter(pk=record.pk).delete()
            else:
                IdempotencyRecord.objects.filter(pk=record.pk).update(
                    status_code=resp.status_code, response=json.loads(json.dumps(resp.data, default=str)))
            return resp

        return wrapper

    return decorator
