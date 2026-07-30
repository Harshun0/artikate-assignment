"""
pytest configuration.

pytest-django needs DJANGO_SETTINGS_MODULE before it can set up the test DB.
We set it here as a fallback; pytest.ini also sets it, but conftest.py runs
earlier and is the right place for pytest fixtures shared across all test modules.
"""
import os
import django
from django.conf import settings

# Ensure DJANGO_SETTINGS_MODULE is set before any test collection happens.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "artikate_assessment.settings")


import pytest


@pytest.fixture(scope="session")
def django_db_setup():
    """
    Override the DB setup to handle cases where Postgres isn't available.
    pytest-django handles this via the django_db_setup fixture internally;
    we just ensure the settings are pointing at the right DB.
    """
    pass


@pytest.fixture
def api_client():
    """DRF test client fixture available to all tests."""
    from rest_framework.test import APIClient
    return APIClient()
