"""
Artisans already on JobCatch when the registration fee was introduced keep
working without paying:
  - anyone who already paid the artisan verification fee counts as paid
    (registration_paid_at = when they paid);
  - anyone with at least one service (listed now or before), or who is already
    work-verified, is waived.
New artisans pay the fee before they can submit details or list services.
"""
from django.db import migrations


def forwards(apps, schema_editor):
    ArtisanProfile = apps.get_model("accounts", "ArtisanProfile")
    Service = apps.get_model("catalog", "Service")
    Application = apps.get_model("verification", "ArtisanVerificationApplication")

    for app in Application.objects.filter(fee_paid_at__isnull=False).only("artisan_id", "fee_paid_at"):
        ArtisanProfile.objects.filter(pk=app.artisan_id, registration_paid_at__isnull=True).update(
            registration_paid_at=app.fee_paid_at)

    listed = Service.objects.values_list("artisan_id", flat=True).distinct()
    ArtisanProfile.objects.filter(registration_paid_at__isnull=True).filter(pk__in=listed).update(
        registration_waived=True)
    ArtisanProfile.objects.filter(registration_paid_at__isnull=True, is_work_verified=True).update(
        registration_waived=True)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0014_artisan_registration_fee"),
        ("catalog", "0002_category_kind_alter_category_name_and_more"),
        ("verification", "0003_alter_verification_document"),
    ]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
