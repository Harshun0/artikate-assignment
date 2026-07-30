# DESIGN.md — Section 2: Async Job Queue Architecture

## 1. Technology Choice: Celery + Redis vs Alternatives

### The contenders

**Django-Q2**
- Simpler setup: no separate worker process binary, uses Django's ORM as the
  broker by default (no Redis required for small setups).
- Weaker ecosystem: fewer integrations, less monitoring tooling, smaller
  community. Its cluster model is less well understood operationally.
- No built-in Flower equivalent. Monitoring means querying the DB directly or
  building your own dashboard.
- **Verdict:** Good for simple background jobs on small projects. Not the right
  choice when you need observable rate-limiting and burst handling.

**Custom queue (DB-backed, polling)**
- Zero operational dependencies: just your existing DB.
- Scales poorly: polling creates constant DB load even when idle; can't burst
  to high throughput without increasing poll frequency and hammering the DB.
- You end up re-implementing retry backoff, dead-lettering, worker lifecycle —
  all things Celery has solved and battle-tested over 15 years.
- **Verdict:** Fine for 10 jobs/day. A liability at 200/min.

**Celery + Redis**
- Celery is the de facto standard for Python background tasks. The community
  is large; the patterns (acks_late, retry_backoff, Flower) are documented and
  understood by most Django engineers you'd hire.
- Redis as a broker gives O(1) LPUSH/RPOP for queue operations. Under the
  "200/min sustained, 2000 burst in 10s" scenario, Redis handles this without
  breaking a sweat — it can do ~100k ops/sec on modest hardware.
- Flower provides a real-time web UI showing active workers, task history,
  rate, and failures. Invaluable for operating a queue you can't see otherwise.
- Redis doubles as the rate-limiter backend (sorted sets for sliding window),
  so we get two features from one dependency.
- **Verdict:** Chosen. Mature, observable, right tool for the stated throughput.

---

## 2. Rate Limiting Strategy: Sliding Window vs Alternatives

### Fixed window — and why it's wrong for this scenario

A fixed window counter resets at a clock boundary: "max 200 requests in the
minute 12:00–12:01, then reset, then 200 in 12:01–12:02."

**The boundary burst problem:**

```
Window 1:  11:59:00 → 12:00:00   [200 requests allowed]
Window 2:  12:00:00 → 12:01:00   [200 requests allowed]

Attacker sends:
  11:59:55 — 200 requests  (last 5 seconds of Window 1) ✓ allowed
  12:00:01 — 200 requests  (first 1 second of Window 2) ✓ allowed

Total: 400 requests in ~6 seconds. 2× the stated limit.
```

With our specific constraint — "burst of 2000 in 10 seconds" — a fixed 10-second
window is particularly dangerous: an adversary (or a thundering-herd retry storm)
can send 2000 at second 9, wait for the window to flip, and send another 2000
at second 11. That's 4000 in 2 seconds.

### Token bucket

Tokens refill at a steady rate (e.g. 200/60 = 3.33 tokens/sec). Good for
smoothing bursty traffic. The problem in a distributed multi-worker setting:
you need atomic decrement across workers, which requires either Redis or a
central token service. The implementation is more complex than a sorted set
and doesn't give you a clean "N requests in the last T seconds" count, which
is what email providers actually enforce.

### Sliding window (chosen)

At any moment T, count requests in `[T - window_seconds, T]`. No fixed boundary
to exploit. The window slides with every new request.

**Numerical comparison for our scenario:**

```
Sliding window, limit=200, window=60s:

  T=0:    200 requests → 200 in window → 200th allowed, 201st denied ✓
  T=5:    5 seconds later, 5 seconds of window aged out.
          If no new requests since T=0, all 200 still in window.
          New request → still denied ✓ (correct)
  T=61:   All 200 original requests aged out.
          New request → count=0 → allowed ✓ (correct reset, no boundary trick)

Fixed window would reset at T=60 regardless of when those 200 were sent.
Sliding window resets 60s after EACH request. No boundary to exploit.
```

**Implementation:** Redis sorted set.
- Member: UUID token (unique per request)
- Score: Unix timestamp in milliseconds
- `ZREMRANGEBYSCORE key -inf (now - window_ms)` — remove stale entries
- `ZCARD key` — count remaining
- `ZADD key now_ms token` — record this request if under limit
- `PEXPIRE key (window_ms + buffer)` — avoid memory leak for quiet keys

---

## 3. Atomicity: The Lua Script

### Why GET-then-SET is broken

```python
# BROKEN — race condition
count = redis.zcard(key)          # Worker A reads 199
                                  # Worker B reads 199 (same instant)
if count < 200:
    redis.zadd(key, now, token)   # Worker A writes → count = 200
                                  # Worker B writes → count = 201 ✗
```

With 20 Celery workers all checking the rate limiter at the same millisecond
(e.g. after a burst of tasks is queued), you'd routinely permit 2× the limit.
This is a classic TOCTOU (Time-of-Check/Time-of-Use) race.

### Why Lua is correct

Redis executes Lua scripts atomically. The entire script runs as a single
indivisible operation — no other Redis command can interleave between steps.
Redis is single-threaded for command execution; while the script runs, all
other clients wait.

This gives us compare-and-set semantics without `MULTI/EXEC` transactions
(which would require a `WATCH` round-trip, client-side retry on conflict, and
more network overhead).

The registered script is uploaded to Redis once (via `EVALSHA` after the first
`EVAL`), so subsequent calls are cheap — just a hash lookup on the server.

### When Redis is unavailable

The rate limiter **fails closed**: if the Redis call raises `ConnectionError`,
we return `(allowed=False, ...)` and the task re-queues itself with a delay.

**Why fail closed for transactional email specifically:**

Transactional email providers (Sendgrid, AWS SES, Mailgun) enforce their own
rate limits. If we send a burst unchecked, we risk:

1. **Immediate:** HTTP 429s from the provider → emails not delivered anyway
2. **Short-term:** Provider throttles our account for the next N minutes
3. **Long-term (worst case):** Provider suspends our sending domain for abuse,
   affecting all email for all users until domain reputation is rebuilt (days
   to weeks)

A few delayed emails while Redis recovers (seconds to minutes) is far less
damaging than getting our sending domain blacklisted. Fail closed is the
correct choice here.

If this were a different scenario — say, a rate limiter on a free-tier API
where the worst case is a slightly exceeded quota — fail open might be
reasonable. For email, it's not.

---

## 4. Worker Reliability: SIGKILL, acks_late, and Idempotency

### What happens when a Celery worker is SIGKILL'd

By default (`acks_early`, which is Celery's default despite the confusing name),
the broker acknowledges (ACKs) the message as soon as the worker *picks it up*,
before the task runs. If the worker is then SIGKILL'd, the message is gone
from the queue. The task never ran. Silent data loss.

**`acks_late=True`** changes this: the ACK is sent only *after* the task
function returns. If the worker dies mid-execution:
- The message was never ACK'd
- The broker (Redis) still has it
- Another worker picks it up and re-runs it

**`task_reject_on_worker_lost=True`** handles the specific case of an
unexpected process death (SIGKILL, OOM kill). Without it, Celery would ACK
the message on the assumption the worker chose to stop. With it, Celery sends
a NACK, which tells Redis to re-queue the message.

Together these give **at-least-once delivery**: every task will run *at least*
once, but may run more than once.

### Why the email task must be idempotent

At-least-once delivery means the same task can be delivered twice:

```
Timeline:
  T=0:  Worker A picks up task (order_id=42, type='confirmation')
  T=1:  Worker A sends the email successfully
  T=2:  Worker A is SIGKILL'd before it can ACK
  T=3:  Broker re-queues the message (still un-ACK'd)
  T=4:  Worker B picks up the same task
  T=5:  Worker B sends the email AGAIN → duplicate email to user
```

The fix is an idempotency key stored in `EmailSendLog`. Before sending:

```python
log, created = EmailSendLog.objects.get_or_create(
    order_id=order_id,
    email_type=email_type,
    defaults={"status": "pending"},
)
if not created and log.status == "sent":
    return  # already sent — skip
```

The `unique_together` constraint on `(order_id, email_type)` ensures that even
with concurrent re-deliveries, only one DB row exists and only one send happens.

This is the same pattern Stripe uses for payment idempotency keys: the key is
checked before the side effect (charge/email), not after. The side effect is
only performed once regardless of how many times the request arrives.

**The key insight for interviews:** `acks_late` protects the *message* (ensures
it's not lost). Idempotency protects the *side effect* (ensures it happens
exactly once). You need both. Neither alone is sufficient.

---

## 5. Postgres vs SQLite Decision

SQLite was ruled out for this project for three concrete reasons:

1. **Concurrent writes:** Celery workers write to the DB (EmailSendLog,
   FailedJob, task results). SQLite allows only one writer at a time.
   With 2+ workers, you get `sqlite3.OperationalError: database is locked`
   constantly.

2. **EXPLAIN ANALYZE:** The whole point of Section 1 is demonstrating index
   behaviour. Postgres's EXPLAIN output shows `Seq Scan`, `Index Scan`,
   `Hash Join`, actual row counts, and timing. SQLite's EXPLAIN shows VM
   bytecode. You can't use it to prove your fix worked at the DB layer.

3. **Index types:** Postgres supports partial indexes, GIN indexes for full-text,
   and expression indexes — all relevant to the Django admin Q&A in Section 4.
   SQLite supports basic B-tree indexes only.

The operational cost is minimal: `docker-compose up` starts Postgres automatically.
The `DATABASE_URL` environment variable handles the connection string. No extra
steps for the developer.

**Index behaviour difference worth knowing for interviews:**

On Postgres, `Meta.ordering = ["-created_at"]` appends `ORDER BY created_at DESC`
to every queryset. If `created_at` is not indexed, this is a sequential scan +
sort for large tables. Adding `db_index=True` on `created_at` (or a composite
index like `(customer_id, created_at)`) turns it into an index scan — O(log N)
instead of O(N). SQLite would also use an index for this, but the EXPLAIN output
won't show you the cost difference in a readable way.
