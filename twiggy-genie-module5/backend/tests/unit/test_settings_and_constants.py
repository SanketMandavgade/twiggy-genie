import pytest

from app.config import normalize_database_url
from app.constants import ALLERGENS, DIETS, VEG_TYPES
from scripts import inspect_data


@pytest.mark.parametrize("given, expected", [
    ("postgres://u:p@host:5432/db", "postgresql+psycopg://u:p@host:5432/db"),
    ("postgresql://u:p@host/db", "postgresql+psycopg://u:p@host/db"),
    ("postgresql+psycopg://u:p@host/db", "postgresql+psycopg://u:p@host/db"),
])
def test_database_url_is_normalized_for_psycopg3(given, expected):
    assert normalize_database_url(given) == expected


def test_app_vocabularies_match_the_inspector():
    # Two copies exist on purpose (the inspector is standalone); this stops them drifting apart.
    assert set(ALLERGENS) == inspect_data.ALLERGENS
    assert set(VEG_TYPES) == inspect_data.VEG_TYPES
    assert set(DIETS) == inspect_data.DIETS
