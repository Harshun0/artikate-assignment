"""
Celery application entry point.

WHY a separate celery.py file instead of putting this in settings or __init__?
Celery needs to be importable as a module by the worker process before Django's
app registry is fully loaded. Putting it here (and importing it in __init__.py)
ensures `celery -A artikate_assessment worker` finds the app correctly.

The `autodiscover_tasks()` call scans every INSTALLED_APP for a tasks.py file,
so we don't have to manually import each task module. This is the conventional
Django-Celery integration pattern.
"""

import os
from celery import Celery

# Tell Celery where Django's settings module lives.
# This must happen before the Celery app is instantiated.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "artikate_assessment.settings")

app = Celery("artikate_assessment")

# Namespace "CELERY_" means all Celery config keys in settings.py must be
# prefixed with CELERY_ (e.g. CELERY_BROKER_URL). This keeps them grouped
# and avoids collision with Django's own settings namespace.
app.config_from_object("django.conf:settings", namespace="CELERY")

# Scan INSTALLED_APPS for tasks.py modules automatically.
app.autodiscover_tasks()
