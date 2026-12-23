"""
New job-posting prices (December 2026): Standard ₦25,000, Featured ₦50,000,
Premium ₦75,000 — one job each, rising visibility. The older packages are
retired (no longer sold); credits employers already bought keep working.
Prices and terms stay editable in Django admin (Listings › Job packages).
"""
from decimal import Decimal

from django.db import migrations

NEW = [
    dict(slug="standard-job", name="Standard", sort_order=10, price=Decimal("25000"),
         job_credits=1, listing_days=30, validity_days=90, is_featured=False, on_home_page=False,
         highlight_label="",
         description="One job listing, live for 30 days.",
         features=["1 job listing", "Live for 30 days", "Applicants straight to your dashboard"]),
    dict(slug="featured-job", name="Featured", sort_order=20, price=Decimal("50000"),
         job_credits=1, listing_days=30, validity_days=90, is_featured=True, on_home_page=False,
         highlight_label="More applicants",
         description="Pinned to the top of job search for 30 days.",
         features=["1 job listing", "Pinned to the top of job search", "Featured badge", "Live for 30 days"]),
    dict(slug="premium-job", name="Premium", sort_order=30, price=Decimal("75000"),
         job_credits=1, listing_days=60, validity_days=90, is_featured=True, on_home_page=True,
         highlight_label="Maximum reach",
         description="Top of job search and on the home page, live for 60 days.",
         features=["1 job listing", "Pinned to the top of job search", "Shown on the JobCatch home page",
                   "Featured badge", "Live for 60 days"]),
]
NEW_SLUGS = [p["slug"] for p in NEW]


def forwards(apps, schema_editor):
    JobPackage = apps.get_model("listings", "JobPackage")
    JobPackage.objects.exclude(slug__in=NEW_SLUGS).update(is_active=False)
    for spec in NEW:
        spec = dict(spec)
        slug = spec.pop("slug")
        JobPackage.objects.update_or_create(slug=slug, defaults={**spec, "is_active": True})


def backwards(apps, schema_editor):
    JobPackage = apps.get_model("listings", "JobPackage")
    JobPackage.objects.filter(slug__in=NEW_SLUGS).update(is_active=False)
    JobPackage.objects.filter(slug__in=["single-post", "featured-post", "bulk-5", "bulk-10"]).update(is_active=True)


class Migration(migrations.Migration):
    dependencies = [("listings", "0003_jobpackage_on_home_page_packagepurchase_on_home_page_and_more")]
    operations = [migrations.RunPython(forwards, backwards)]
