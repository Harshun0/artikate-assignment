"""
Django settings for artikate_assessment.

PHILOSOPHY: settings are read from environment variables (via python-dotenv)
so the same codebase runs in Docker, CI, and local dev with different configs.
Secrets never live in this file — see .env.example.
"""

import os
from pathlib import Path

# python-dotenv loads .env into os.environ at startup.
# We do this here so manage.py, wsgi.py, and asgi.py all pick it up.
from dotenv import load_dotenv
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "True") == "True"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")

# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third-party
    "rest_framework",
    "silk",                      # django-silk: request/query profiler
    "django_celery_results",     # stores Celery task results in DB
    # Our apps
    "orders",
    "notifications",
    "tenants",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # silk must come after SessionMiddleware / before the view layer
    "silk.middleware.SilkyMiddleware",
    # Multi-tenant: extracts tenant from subdomain or JWT, sets ContextVar
    "tenants.middleware.TenantMiddleware",
]

ROOT_URLCONF = "artikate_assessment.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "artikate_assessment.wsgi.application"

# ---------------------------------------------------------------------------
# Database
# WHY Postgres:
#   1. SQLite doesn't support concurrent writes — Celery workers would get
#      "database is locked" errors constantly.
#   2. EXPLAIN ANALYZE in Postgres shows seq scan vs index scan, which is the
#      only way to actually *see* whether your fix worked at the DB layer.
#      SQLite's EXPLAIN output is VM bytecode, not a query plan.
#   3. Meta.ordering on a queryset with many rows triggers an ORDER BY — on
#      Postgres you can add an index to make it free; on SQLite indexes are
#      less impactful and harder to demonstrate.
# ---------------------------------------------------------------------------
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgres://artikate:artikate_secret@localhost:5432/artikate_dev",
)

# Parse DATABASE_URL manually (avoids adding dj-database-url dep)
def parse_db_url(url):
    """Minimal DATABASE_URL parser. Handles postgres://user:pass@host:port/db."""
    import re
    m = re.match(
        r"postgres://(?P<user>[^:]+):(?P<password>[^@]+)@(?P<host>[^:]+):(?P<port>\d+)/(?P<name>.+)",
        url,
    )
    if not m:
        raise ValueError(f"Cannot parse DATABASE_URL: {url}")
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": m.group("name"),
        "USER": m.group("user"),
        "PASSWORD": m.group("password"),
        "HOST": m.group("host"),
        "PORT": m.group("port"),
    }

DATABASES = {"default": parse_db_url(DATABASE_URL)}

# ---------------------------------------------------------------------------
# Celery
# WHY Redis as both broker AND result backend:
#   - Broker: Redis lists give O(1) push/pop. RabbitMQ is more durable but
#     heavier operationally. For a single-service assessment, Redis suffices.
#   - Result backend: We store results in Redis AND the DB (django-celery-
#     results). The DB copy gives us queryable history; Redis copy is fast.
# ---------------------------------------------------------------------------
CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://localhost:6379/0")
CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", "redis://localhost:6379/0")
CELERY_RESULT_EXTENDED = True  # store task args/kwargs in result for debugging

# acks_late: task acknowledgement happens AFTER the task completes, not when
# the worker picks it up. This means if the worker is SIGKILL'd mid-task,
# the broker still has the message and another worker will re-run it.
# Combined with task_reject_on_worker_lost=True (set per-task), this gives
# at-least-once delivery. See DESIGN.md §4 for the idempotency implications.
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True

CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = "UTC"

# ---------------------------------------------------------------------------
# django-silk profiler
# ---------------------------------------------------------------------------
SILKY_PYTHON_PROFILER = False      # CPU profiler off by default (adds overhead)
SILKY_ANALYZE_QUERIES = True       # attach EXPLAIN to each captured query
SILKY_MAX_RECORDED_REQUESTS = 1000

# ---------------------------------------------------------------------------
# JWT secret (Section 3 — tenant auth)
# ---------------------------------------------------------------------------
JWT_SECRET = os.environ.get("JWT_SECRET", "dev-jwt-secret-change-me")

# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# Logging — show SQL queries in DEBUG mode
# ---------------------------------------------------------------------------
if DEBUG:
    LOGGING = {
        "version": 1,
        "disable_existing_loggers": False,
        "handlers": {
            "console": {"class": "logging.StreamHandler"},
        },
        "loggers": {
            "django.db.backends": {
                "handlers": ["console"],
                "level": "DEBUG",
                "propagate": False,
            },
        },
    }
