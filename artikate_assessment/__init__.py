# Importing the Celery app here ensures it's initialised when Django starts.
# Without this, `from artikate_assessment.celery import app` in tasks.py
# would work, but `celery -A artikate_assessment` would fail to find the app
# unless DJANGO_SETTINGS_MODULE is already set.
from .celery import app as celery_app

__all__ = ("celery_app",)
