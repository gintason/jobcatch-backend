"""Root URL configuration."""
from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from apps.common.health import healthz
from apps.common.media import serve_public_media

def _throttled_admin_login(login_view):
    """
    Django admin's login has no attempt limit of its own: cap failed sign-ins per
    username (10 / 15 min) and per IP (30 / 15 min), so staff passwords can't be
    brute-forced through /admin/.
    """
    from functools import wraps

    from django.http import HttpResponse

    from apps.common.security import FailureCounter, client_ip

    @wraps(login_view)
    def view(request, *args, **kwargs):
        if request.method != "POST":
            return login_view(request, *args, **kwargs)
        counters = [FailureCounter("admin-login", request.POST.get("username", ""), limit=10, window_seconds=900),
                    FailureCounter("admin-login-ip", client_ip(request), limit=30, window_seconds=900)]
        if any(c.blocked() for c in counters):
            return HttpResponse("Too many failed sign-in attempts. Try again in 15 minutes.", status=429)
        response = login_view(request, *args, **kwargs)
        if request.user.is_authenticated:
            counters[0].reset()
        else:
            for c in counters:
                c.fail()
        return response

    return view


admin.site.login = _throttled_admin_login(admin.site.login)

urlpatterns = [
    # Unthrottled liveness probe — see apps/common/health.py.
    path("healthz/", healthz, name="healthz"),

    path("admin/", admin.site.urls),

    # --- API v1 ---
    path("api/v1/auth/", include("apps.accounts.urls")),
    path("api/v1/", include("apps.accounts.api_urls")),   # profiles, portfolio, job-videos
    path("api/v1/", include("apps.catalog.urls")),         # categories, services
    path("api/v1/", include("apps.jobs.urls")),            # cvs (jobs/applications in 2C)
    path("api/v1/", include("apps.bookings.urls")),        # bookings + lifecycle actions
    path("api/v1/", include("apps.reviews.urls")),         # reviews
    path("api/v1/", include("apps.payments.urls")),        # payments + webhook
    path("api/v1/", include("apps.subscriptions.urls")),   # subscription history
    path("api/v1/", include("apps.verification.urls")),    # verification workflow
    path("api/v1/", include("apps.notifications.urls")),   # notification inbox
    path("api/v1/", include("apps.matching.urls")),        # geo-matching engine
    path("api/v1/", include("apps.messaging.urls")),       # conversations + message history
    path("api/v1/", include("apps.ai.urls")),              # AI chatbot (RAG + tools)
    path("api/v1/", include("apps.public.urls")),          # public home-page data (no auth)
    path("api/v1/", include("apps.cvservice.urls")),      # paid CV service
    path("api/v1/", include("apps.kyc.urls")),            # employer KYC
    path("api/v1/", include("apps.listings.urls")),       # paid job listing packages
    path("api/v1/", include("apps.billing.urls")),        # wallet + bill payments (VTU)
    path("api/v1/", include("apps.engagement.urls")),     # upgrade prompts, seeker Pro, job alerts
    path("api/v1/", include("apps.complaints.urls")),     # complaint box
    path("api/v1/", include("apps.dispatch.urls")),       # dispatch & delivery
    path("api/v1/", include("apps.referrals.urls")),      # invite friends
    path("api/v1/", include("apps.transfers.urls")),      # wallet & bank transfers

    # --- OpenAPI schema + docs ---
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
]

# Serve user uploads (photos, CVs, videos) from the app itself.
#
# NOTE: django.conf.urls.static.static() is a no-op when DEBUG=False — it returns
# an empty list, silently registering no route at all. So the serve view is wired
# up directly. Needed because uploads live on a Render persistent disk rather
# than object storage; when an S3 bucket IS configured, production.py sets
# SERVE_MEDIA=False and S3 serves the files instead.
if settings.DEBUG or getattr(settings, "SERVE_MEDIA", False):
    urlpatterns += [
        # Refuses anything under MEDIA_ROOT/_private (KYC documents).
        re_path(r"^media/(?P<path>.*)$", serve_public_media),
    ]
