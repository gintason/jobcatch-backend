import pytest

from apps.common.testing import artisans_registered  # noqa: F401


@pytest.fixture(autouse=True)
def _artisans_registered(artisans_registered):  # noqa: F811
    """These tests predate the artisan registration fee: their artisans count as registered."""
