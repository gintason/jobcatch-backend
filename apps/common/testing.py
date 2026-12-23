"""Test helpers shared across apps."""
import pytest


@pytest.fixture
def artisans_registered():
    """
    Treat every artisan profile created during the test as registered (fee paid).
    For tests written before the artisan registration fee existed, which aren't
    about the fee itself.
    """
    from django.db.models.signals import pre_save

    from apps.accounts.models import ArtisanProfile

    def mark(sender, instance, **kwargs):
        if instance._state.adding and not instance.registration_paid_at:
            instance.registration_waived = True

    pre_save.connect(mark, sender=ArtisanProfile, dispatch_uid="test-artisans-registered")
    yield
    pre_save.disconnect(sender=ArtisanProfile, dispatch_uid="test-artisans-registered")
