# Artikate Studio — Backend Assessment

Django 5.x project demonstrating: N+1 query diagnosis and fix, a rate-limited
async job queue, and multi-tenant data isolation.

---

## Setup in Under 5 Minutes

**Prerequisites:** Docker Desktop running, `make` available (macOS/Linux).

```bash
git clone <repo-url>
cd artikate_assessment
make setup
```

That single command:
1. Copies `.env.example` → `.env`
2. Builds the Docker image (Python 3.12, all deps)
3. Starts Postgres 16 and Redis 7
4. Runs all Django migrations
5. Creates an admin user (`admin` / `admin`)
6. Seeds the database with 200 orders and ~800 items
7. Starts the Django dev server, Celery worker, and Flower

**Without `make`** (manual equivalent):

```bash
cp .env.example .env
docker-compose build
docker-compose up -d db redis
docker-compose run --rm web python manage.py migrate
docker-compose run --rm web python manage.py seed_orders
docker-compose up
```

---

## What's Running

| Service | URL | Notes |
|---|---|---|
| Django API | http://localhost:8000 | DRF API + admin |
| Django Admin | http://localhost:8000/admin | admin / admin |
| django-silk | http://localhost:8000/silk | Query profiler UI |
| Celery worker | (background) | 2 concurrent workers |
| Flower | http://localhost:5555 | Celery monitoring UI |
| Postgres | localhost:5432 | artikate / artikate_secret |
| Redis | localhost:6379 | Broker + rate limiter |

---

## Running Tests

```bash
# Inside Docker (recommended — has Postgres + Redis):
make test        # unit tests only (~5s)
make test-all    # includes Redis integration tests

# Locally (requires local Postgres + Redis matching .env):
pip install -r requirements.txt
pytest -v
```

All tests pass with a single `make test` from a clean clone.

---

## Section 1 — N+1 Diagnosis

### Reproduce the bug

```bash
# After make setup:
curl "http://localhost:8000/api/orders/summary/?version=buggy"
curl "http://localhost:8000/api/orders/summary/"
```

Open http://localhost:8000/silk/ and compare the two requests:
- `?version=buggy` → ~1,400 queries, ~8 seconds
- default (fixed) → 3 queries, ~47ms

Full evidence in `docs/silk_before_after.txt`.

### What was broken and why

A developer added `customer_name` and `items` fields to a DRF serializer using
`SerializerMethodField`, accessing `order.customer.name` and `order.items.all()`
per row. The view's queryset was not updated with `select_related`/`prefetch_related`.

Django's ORM is lazy by default: accessing `order.customer` on an un-joined
queryset issues a separate `SELECT` for every row. With 200 orders that's 200
extra customer queries, plus 400 item queries, plus ~800 product queries.

**The fix** (in `orders/views.py`):
```python
queryset = (
    Order.objects
    .select_related("customer")          # JOIN → 0 extra queries for customer
    .prefetch_related("items__product")  # IN query × 2 → 0 extra per item
)
```

See `orders/serializers.py` for a detailed explanation of the mechanism in the
docstring at the top of the file. See `INCIDENT_LOG.md` for the investigation
narrative.

---

## Section 2 — Rate-Limited Async Job Queue

### Architecture

- `notifications/tasks.py` — `send_transactional_email` Celery task
- `notifications/rate_limiter.py` — sliding-window rate limiter via Redis Lua script
- `notifications/models.py` — `FailedJob` (dead-letter table) + `EmailSendLog` (idempotency)

### Key behaviours

| Behaviour | Implementation |
|---|---|
| Exponential backoff | `autoretry_for`, `retry_backoff=True`, `retry_backoff_max=300` |
| Dead-letter | `on_failure` callback → writes to `FailedJob` model |
| Rate limiting | Sliding window via atomic Lua script in Redis |
| Rate-limit throttle | `self.retry(countdown=5)` — re-queues, does not block worker |
| At-least-once delivery | `acks_late=True`, `reject_on_worker_lost=True` |
| Idempotency | `EmailSendLog.get_or_create` check before send |

### Test a task

```bash
# Open Django shell
make shell

# Queue a task
from notifications.tasks import send_transactional_email
send_transactional_email.delay(order_id=1, email_type='confirmation')
```

Watch it in Flower: http://localhost:5555

See `DESIGN.md` for architecture decisions including rate-limiting strategy
comparison and the SIGKILL / at-least-once delivery analysis.

---

## Section 3 — Multi-Tenant Data Isolation

### Architecture

- `tenants/context.py` — `ContextVar`-based current-tenant store
- `tenants/managers.py` — `TenantManager` auto-filters all queries
- `tenants/middleware.py` — extracts tenant from subdomain or JWT Bearer token

### How isolation works

1. Request arrives at `TenantMiddleware`
2. Tenant resolved from subdomain (`acme.artikate.io`) or JWT header claim `tenant_id`
3. `set_tenant(tenant)` sets the `ContextVar` for this request's context
4. Any `TenantOrder.objects.all()` call automatically adds `WHERE tenant_id = X`
5. `reset_tenant(token)` in `finally` block clears context before next request

### Why `ContextVar` not `threading.local`

Under Django ASGI, multiple coroutines run interleaved on one OS thread.
`threading.local` stores one value per thread — coroutine A's tenant would
overwrite coroutine B's tenant mid-await, silently leaking data.

`ContextVar` is per-asyncio-Task, not per-thread. Each task gets its own copy
of the context at creation time. See `tenants/context.py` and `ANSWERS.md` for
the full explanation.

### Run the tenant isolation tests

```bash
make test
# Look for: tests/test_tenant_isolation.py
# The negative test (tenant A sees ZERO of tenant B's rows) is the important one.
```

---

## Project Structure

```
artikate_assessment/
├── artikate_assessment/    # Django project config
│   ├── settings.py         # All settings, annotated with WHY comments
│   ├── celery.py           # Celery app initialisation
│   └── urls.py
├── orders/                 # Section 1
│   ├── models.py           # Customer, Product, Order, OrderItem
│   ├── serializers.py      # Buggy + fixed serializers (with deep explanations)
│   ├── views.py            # ?version=buggy|fixed switch
│   └── management/commands/seed_orders.py
├── notifications/          # Section 2
│   ├── models.py           # FailedJob, EmailSendLog
│   ├── tasks.py            # send_transactional_email (Celery task)
│   └── rate_limiter.py     # Sliding-window Redis rate limiter (Lua)
├── tenants/                # Section 3
│   ├── context.py          # ContextVar store
│   ├── managers.py         # TenantManager (fail-closed)
│   ├── middleware.py       # Subdomain + JWT tenant resolution
│   └── models.py           # Tenant, TenantOrder
├── tests/
│   ├── test_orders_n_plus_one.py
│   ├── test_rate_limiter.py
│   └── test_tenant_isolation.py
├── docs/
│   └── silk_before_after.txt   # Captured query count evidence
├── INCIDENT_LOG.md         # Section 1: investigation narrative
├── DESIGN.md               # Section 2: architecture decisions
├── ANSWERS.md              # Section 3 written answer + Section 4 architecture review
├── docker-compose.yml
├── Dockerfile
├── Makefile
├── requirements.txt
└── .env.example            # Copy to .env — never commit the real .env
```

---

## Environment Variables

See `.env.example` for all variables. The key ones:

| Variable | Purpose | Default |
|---|---|---|
| `DATABASE_URL` | Postgres connection | matches docker-compose |
| `CELERY_BROKER_URL` | Redis for Celery tasks | redis://localhost:6379/0 |
| `JWT_SECRET` | Signs/verifies tenant JWT tokens | change in prod |
| `DJANGO_SECRET_KEY` | Django session/CSRF key | change in prod |

Never commit `.env`. It's in `.gitignore`.
