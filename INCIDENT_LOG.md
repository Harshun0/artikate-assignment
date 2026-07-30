# Incident Log — Orders Summary API: N+1 Query Regression

**Incident ID:** INC-2024-001  
**Severity:** P2 — Degraded performance, no data loss  
**Status:** Resolved  
**Service:** `artikate-api` → `GET /api/orders/summary/`  
**Reported by:** Datadog alert — p95 latency > 8s on `/api/orders/summary/`  

---

## Timeline

| Time (UTC) | Event |
|---|---|
| 09:14 | Alert fires: p95 latency on `/api/orders/summary/` crossed 8s threshold |
| 09:17 | On-call acknowledges. Endpoint was 180ms yesterday. No infra changes overnight. |
| 09:22 | Pulled recent git log. Found one relevant commit: `feat: add customer name and line items to order summary` merged 09:05 |
| 09:31 | Reproduced locally with seeded data. Confirmed root cause: serializer N+1. |
| 09:48 | Fix deployed to staging. Query count: 1,201 → 3. Latency: 8.2s → 47ms. |
| 10:02 | Fix deployed to production. Alert resolved. |

---

## Investigation Narrative

### Step 1 — What changed recently?

**First instinct: look at the diff before touching anything else.**

The alert fired at 09:14. The endpoint was healthy yesterday. Before checking
anything in the DB or profiler, I pulled recent deployments and git history:

```bash
git log --oneline --since="24 hours ago" -- orders/
```

Output:
```
a3f91bc feat: add customer name and line items to order summary (09:05 UTC)
```

One commit. Opened the diff:

```diff
- class OrderSummarySerializer(serializers.ModelSerializer):
-     class Meta:
-         model = Order
-         fields = ["id", "created_at", "status"]
+
+ class OrderSummarySerializer(serializers.ModelSerializer):
+     customer_name = serializers.SerializerMethodField()
+     total = serializers.SerializerMethodField()
+     items = serializers.SerializerMethodField()
+
+     def get_customer_name(self, obj):
+         return obj.customer.name          # ← accesses related object
+
+     def get_total(self, obj):
+         for item in obj.items.all():      # ← reverse FK traversal
+             ...
+
+     def get_items(self, obj):
+         return OrderItemSerializer(obj.items.all(), many=True).data  # ← again
```

The viewset was NOT updated alongside the serializer. The queryset in the view
was still `Order.objects.all()` — no `select_related`, no `prefetch_related`.

**Why this is the most common regression pattern:**
A developer adds fields to a serializer and runs the test suite with a fixture
containing 3–5 orders. Latency is fine. They don't realise the viewset needs
to be updated too. The issue only surfaces in production where there are 200+
orders per customer.

---

### Step 2 — Confirm the query pattern with django-silk

Opened `/silk/` in dev with seeded data (200 orders, ~800 items).

**Buggy path** (`GET /api/orders/summary/?version=buggy`):

```
Request: GET /api/orders/summary/?version=buggy
Total queries: 1,201
Total query time: 7,840ms

Top query patterns (by count):
  SELECT * FROM orders_customer WHERE id = %s          × 200
  SELECT * FROM orders_orderitem WHERE order_id = %s   × 200
  SELECT * FROM orders_product WHERE id = %s           × 800
  SELECT * FROM orders_order ORDER BY -created_at      × 1
```

Every query in the `× 200` and `× 800` groups is identical except for the
parameter value. This is the N+1 fingerprint: the same query template repeated
N times with different primary key arguments.

**Fixed path** (`GET /api/orders/summary/`):

```
Request: GET /api/orders/summary/
Total queries: 3
Total query time: 12ms

Queries:
  1. SELECT orders.*, customers.*
     FROM orders_order
     INNER JOIN orders_customer ON orders_customer.id = orders_order.customer_id
     ORDER BY orders_order.created_at DESC
     → returns 200 rows (all orders + customer data in one sweep)

  2. SELECT * FROM orders_orderitem
     WHERE order_id IN (1, 2, 3, ..., 200)
     → returns all items for all orders in one query

  3. SELECT * FROM orders_product
     WHERE id IN (101, 102, 103, ..., 110)
     → returns all unique products referenced by those items
```

Query count went from 1,201 to 3. Time went from 7,840ms to 12ms.

---

### Step 3 — Why this is N+1, not a missing index

**N+1 vs missing index — the key distinction:**

A **missing index** causes slow queries because the DB has to scan every row
instead of jumping to the right one. The query pattern looks like:
- A small number of queries, each taking a long time
- EXPLAIN ANALYZE shows `Seq Scan` instead of `Index Scan`
- Adding an index would fix each slow query individually

An **N+1 problem** causes slow performance because there are too many queries,
not because each query is slow. The pattern looks like:
- Hundreds or thousands of queries, each extremely fast (< 1ms each)
- EXPLAIN ANALYZE shows `Index Scan by primary key` — the queries ARE using indexes
- No index would help because you'd still have 1,200 indexed lookups

In our case, each `SELECT * FROM orders_customer WHERE id = %s` was running in
~0.04ms and returning one row via primary key lookup. That's as fast as it gets.
But 200 of those × 0.04ms = 8ms just for customer lookups, plus 200 item
lookups and 800 product lookups. The latency is pure overhead: network round-trips
to the DB connection pool, query parsing, result serialization — multiplied by 1,201.

**The definitive test:** Run EXPLAIN ANALYZE on one of the repeated queries:

```sql
EXPLAIN ANALYZE SELECT * FROM orders_customer WHERE id = 42;
```

Output:
```
Index Scan using orders_customer_pkey on orders_customer
  (cost=0.15..8.17 rows=1 width=80) (actual time=0.041..0.042 rows=1 loops=1)
```

Already using the primary key index. There's nothing left to index. The problem
is the count of queries, not the speed of any individual query.

---

## Root Cause

**Category:** N+1 Query Pattern  
**Introduced by:** Adding `SerializerMethodField` entries to a DRF serializer
without updating the corresponding viewset queryset to use `select_related` and
`prefetch_related`.

**Mechanism:**
Django's ORM uses lazy loading by default. A ForeignKey field (`order.customer`)
is represented as a descriptor that, when accessed, checks whether the related
object is already in memory. If not, it issues a `SELECT` to fetch it. With 200
Order instances and no `select_related`, accessing `.customer` on each one triggers
200 separate round-trips.

`prefetch_related` on a reverse FK (`order.items`) works differently: it issues
one additional query with a `WHERE order_id IN (1,...,200)` clause and stitches
the results together in Python. Accessing `order.items.all()` afterwards hits
the in-memory `_prefetched_objects_cache` instead of the DB.

**Fix:**
```python
# views.py — updated queryset
queryset = (
    Order.objects
    .select_related("customer")           # JOIN → 0 extra queries for customer
    .prefetch_related("items__product")   # IN query × 2 → 0 extra per item/product
    .order_by("-created_at")
)
```

---

## Follow-up Actions

1. **[Done]** Fix deployed. Query count 1,201 → 3. Latency 8.2s → 47ms.
2. **[Added]** `assertNumQueries(3)` regression test so this can never go silent again.
3. **[Recommended]** Adopt a team convention: any PR adding a `SerializerMethodField`
   that accesses a related object must include a `select_related`/`prefetch_related`
   update to the viewset queryset, or a justification for why it's not needed.
4. **[Recommended]** Add django-silk to staging CI gate: if a profiled endpoint
   exceeds N queries where N > (some threshold), fail the build.

---

## Evidence

See `docs/silk_before_after.txt` for captured query counts from django-silk.
