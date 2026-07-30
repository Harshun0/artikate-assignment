# ANSWERS.md — Section 3 Written Answer + Section 4 Architecture Review

---

## Section 3 — Why threading.local Breaks Under Django Async/ASGI

`threading.local` stores one value per OS thread. In synchronous Django with a
forking WSGI server (gunicorn sync workers), each HTTP request runs in its own
dedicated thread for its entire lifetime. Thread A handles Request 1; Thread B
handles Request 2. They never share state. `threading.local` works here.

Under ASGI — Django's async mode — this assumption breaks. The asyncio event
loop runs many coroutines on a **single OS thread**, interleaving them at every
`await` point. Consider:

```python
# Coroutine for Request A (tenant = TenantA)
async def handle_request_a():
    threading.local().tenant = TenantA
    data = await some_db_call()        # ← yields control here
    # ... another coroutine runs on this thread while we wait ...
    return render(data)                # threading.local().tenant could be TenantB now

# Coroutine for Request B (tenant = TenantB) runs while A is awaiting
async def handle_request_b():
    threading.local().tenant = TenantB  # overwrites A's value on the same thread
    ...
```

When Request A resumes after its `await`, `threading.local().tenant` is now
`TenantB` — set by Request B while A was suspended. There is no exception; the
wrong tenant's data is silently returned. This is a real, exploitable data leak.

The same problem occurs with gevent workers in gunicorn: many greenlets share a
single OS thread and `threading.local` is not greenlet-safe.

**Why `ContextVar` doesn't have this problem:**

Python's `contextvars.ContextVar` is scoped per *asyncio Task* (or per
*greenlet*), not per thread. When `asyncio.create_task()` creates a new
coroutine, Python automatically calls `contextvars.copy_context()` to give it
an independent copy of the current context. Changes made inside the task don't
affect the parent context.

```python
# Using ContextVar — correct under ASGI
async def handle_request_a():
    token = _current_tenant.set(TenantA)   # sets in THIS task's context only
    data = await some_db_call()            # yields control; other coroutines
                                           # have their own context copies
    reset_tenant(token)                    # resets THIS task's context
    return render(data)                    # _current_tenant is still TenantA ✓
```

The `ContextVar` value propagates to child tasks (spawned with
`asyncio.create_task()`), but changes in children don't propagate back to
parents. This is a clean, explicit ownership model — exactly what multi-tenant
isolation requires.

**Interview summary:** `threading.local` is per-OS-thread. `ContextVar` is
per-asyncio-Task. Under ASGI, multiple Tasks share one thread; only `ContextVar`
correctly isolates them.

---

## Section 4A — Django Admin at 500k+ Rows

At small scale, Django admin just works. At 500k+ rows, three specific
mechanisms cause visible pain in the changelist view.

**1. N+1 from related object display (`list_select_related`)**

If your `list_display` includes a field from a related model — say, an Order
list showing the Customer name — Django admin calls `str(order.customer)` for
every row in the paginated list. Without intervention, that's 100 queries for
a 100-row page (one SELECT per customer). The fix is `list_select_related =
['customer']` on the `ModelAdmin`. This tells admin to add `SELECT_RELATED` to
the changelist queryset, collapsing it to a single JOIN. The mechanism is
identical to the N+1 fix in Section 1 — it's the same ORM layer; admin just
doesn't apply it by default.

**2. Full-text search with `icontains` (`get_search_results`)**

Django admin's default search implementation generates `ILIKE '%term%'`
(Postgres) or `LIKE '%term%'` (case-insensitive on SQLite). A leading `%`
prevents index use — Postgres cannot use a B-tree index when the match
pattern starts with a wildcard. At 500k rows, this is a sequential scan every
time a user types a search term. Solutions:

- **Postgres trigram index (GIN/GIST):** Install `pg_trgm`, add
  `GinIndex(fields=['name'], opclasses=['gin_trgm_ops'])` to the model, and
  override `get_search_results()` to use `icontains` (which *will* use the
  trigram index, unlike a plain B-tree). This makes `ILIKE '%term%'` fast via
  trigram matching.
- **Dedicated search backend (Elasticsearch/Typesense):** Move search entirely
  out of the DB. Admin overrides `get_search_results()` to call the search
  service and returns a queryset filtered by the returned IDs. More operational
  complexity, better relevance and performance at very large scale.

**3. Expensive `COUNT(*)` on every page load (`show_full_result_count`)**

By default, Django admin runs `SELECT COUNT(*) FROM table WHERE <filters>` on
every changelist page to display "1,234 results." At 500k rows with a complex
filter, this `COUNT(*)` can take hundreds of milliseconds and runs on every
pagination click. Two fixes:

- `show_full_result_count = False` on the `ModelAdmin`: hides the total count
  entirely. The pagination still works (it uses `LIMIT/OFFSET`); you just don't
  show the total.
- Override `get_paginator()` to return a custom `Paginator` subclass that
  returns an estimated count (from `pg_class.reltuples` or a cached value)
  instead of running a live `COUNT(*)`. This gives "approximately 500,000
  results" rather than exact, which is usually fine for operational admin use.

Combined, these three changes convert a changelist from O(N) queries and an
O(N) count scan into a single efficient paginated query.

---

## Section 4B — Offset vs Cursor Pagination

**Offset pagination** (`LIMIT m OFFSET n`) requires the database to read and
discard the first `n` rows before returning `m`. At page 1 this is fast. At
page 500 with 100 rows per page, the DB discards 49,900 rows before returning
100 — the work grows linearly with depth. On a table with millions of rows and
an active write load, deep pagination is measurably slow and gets slower with
each additional page.

The second problem is correctness under concurrent writes. If a user is on
page 5 of an infinite scroll feed and another user inserts a row at the top,
the offset shifts: row 401 in the new state was row 400 in the old state. On
the next scroll, the user sees row 401 twice (it appeared as the last item of
page 4 and the first item of page 5). Deletes cause the opposite: an item
disappears silently between pages. For paginated feeds under active write load,
offset pagination is not just slow — it's semantically incorrect.

**Cursor pagination** (keyset pagination) replaces `OFFSET n` with a `WHERE`
clause on a stable, indexed column:

```sql
-- First page
SELECT * FROM orders ORDER BY id DESC LIMIT 20;
-- Returns rows with IDs [1000, 999, 998, ..., 981]

-- Second page: cursor is last_seen_id = 981
SELECT * FROM orders WHERE id < 981 ORDER BY id DESC LIMIT 20;
```

The DB seeks directly to ID 981 via the primary key index and reads the next
20 rows. No discarded rows, no sequential scan. Performance is O(log N)
regardless of how deep in the result set you are. Inserts and deletes don't
shift the cursor because the cursor is anchored to a specific row value, not a
position.

**The trade-off to name explicitly:** cursor pagination cannot support "jump to
page N" UI or total result counts (both require knowing the full ordered set).
It also requires a stable sort column — typically `id` or `created_at` with a
unique index. For infinite scroll, feed-style, or API-driven pagination where
clients consume pages sequentially, cursor is strictly better. For search
results UIs where users expect "go to page 7", offset is unavoidable — just
understand that deep pages will be slow and slightly incorrect under write load.

DRF's `CursorPagination` class implements this pattern with a base64-encoded
cursor (to obscure the raw ID). The `ordering` attribute must point to a
unique, indexed field.

---

## Weak Spots — Read Before Your Interview

These are the places in this codebase where the explanation is correct but
thin. If an interviewer goes one level deeper, you'll need the extra context
below.

### 1. "Redis is single-threaded" — nuance required

The statement "Lua scripts run atomically because Redis is single-threaded" is
mostly correct but needs a qualifier since Redis 6.0. The I/O layer is now
multi-threaded (for reading/writing network sockets), but **command execution**
(including Lua scripts) is still single-threaded on the main event loop. So
the atomicity claim holds for command execution. If an interviewer pushes on
this, say: "Redis I/O is multi-threaded since 6.0, but the command execution
thread is still single. The Lua script runs entirely on the execution thread,
so no other command can interleave during its execution."

### 2. `prefetch_related` and the IN query size limit

The fix uses `prefetch_related('items__product')` which generates
`WHERE order_id IN (1, 2, ..., N)`. For N=200 this is fine. For N=10,000+,
the IN clause becomes very large and Postgres may choose a less efficient plan.
The practical threshold varies; some teams use `Prefetch` with custom querysets
or chunk the IN query manually for very large datasets. For this assessment's
200-order scenario, it's a non-issue, but worth mentioning if asked.

### 3. ContextVar propagation into Celery tasks

When a Django request spawns a Celery task via `.delay()`, the ContextVar
value does NOT automatically propagate into the Celery worker process. Each
Celery task starts with a fresh context. This is correct and intentional for
most cases — the worker shouldn't inherit the web request's tenant context —
but it means any Celery task that needs to operate on behalf of a tenant must
receive the tenant ID as an explicit argument and call `set_tenant()` itself.
The current `send_transactional_email` task doesn't need tenant context (it
just looks up an order by ID), but if you extended it to do multi-tenant work,
you'd need to pass `tenant_id` as a task argument.

### 4. JWT-based tenant middleware and clock skew

The JWT middleware uses `jwt.decode()` with expiry validation enabled. In
production, the JWT issuer (auth service) and this validator (Django) must have
clocks within ~30 seconds of each other, or valid tokens will appear expired.
The PyJWT library allows a `leeway` parameter to tolerate small skew. The
current implementation doesn't set `leeway`, which is fine for local dev but
should be explicitly set to something like `timedelta(seconds=10)` in production.

### 5. `show_full_result_count = False` is a blunt instrument

Disabling the count display is the fastest fix but removes useful info from
admin operators. The more sophisticated solution — `pg_class.reltuples` for an
approximate count — requires writing a custom Paginator subclass and knowing
that `reltuples` is updated by VACUUM/ANALYZE, not on every write. It can be
stale. Whether "approximately 500,000" is acceptable depends on your ops team.
If you get pushed on this, explain the trade-off: exact requires a live COUNT(*),
approximate requires accepting staleness, hidden requires changing the UX.
