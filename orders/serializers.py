"""
============================================================
  HOW DJANGO'S ORM LAZY-LOADING WORKS — READ THIS FIRST
============================================================

When you access a ForeignKey attribute on a model instance that was fetched
WITHOUT select_related, Django does a *separate round-trip to the database*
for each access. Here's exactly what happens:

    order = Order.objects.get(pk=1)   # SQL: SELECT * FROM orders WHERE id=1
    name = order.customer.name        # SQL: SELECT * FROM customers WHERE id=<order.customer_id>

That second query is issued because `order.customer` is a deferred accessor.
The first time you touch it, Django calls Customer.objects.get(pk=order.customer_id)
behind the scenes, caches the result on the instance, and returns it.

Now imagine you do this in a loop across 200 orders:

    for order in Order.objects.all():   # 1 query → 200 Order rows
        print(order.customer.name)      # 200 queries → 1 Customer row each

Total: 201 queries. This is the N+1 pattern. The "1" is the initial list query;
the "N" is one query per row to resolve the related object.

WHY select_related FIXES IT:
    select_related('customer') rewrites the query to a SQL JOIN:

    SELECT orders.*, customers.*
    FROM orders
    INNER JOIN customers ON customers.id = orders.customer_id

    Now Django has all Customer data in memory from the single query.
    Accessing order.customer.name hits the in-memory cache, zero extra DB calls.

WHY prefetch_related IS DIFFERENT (for reverse FK / M2M):
    You can't JOIN on a reverse FK efficiently because one Order row maps to
    MANY OrderItem rows — a JOIN would multiply Order rows (one per item),
    requiring deduplication. Django does NOT do that.

    Instead, prefetch_related runs a SECOND query:

    SELECT * FROM order_items WHERE order_id IN (1, 2, 3, ..., 200)

    That IN list contains all the order IDs from the first query.
    Django then stitches the results together in Python.
    Total: 2 queries regardless of how many orders there are.

    If you used select_related on a reverse FK, Django would raise an error
    telling you to use prefetch_related instead — the distinction is enforced.

RULE OF THUMB (memorise this):
    - ForeignKey (many-to-one, "belongs to"): use select_related → JOIN
    - Reverse FK / ManyToMany (one-to-many / many-to-many): use prefetch_related → IN query
============================================================
"""

from decimal import Decimal
from rest_framework import serializers
from .models import Order, OrderItem, Product


# ============================================================
# BUGGY VERSION — deliberately triggers N+1 queries
# ============================================================
# ROOT CAUSE: SerializerMethodField that accesses related objects without
# the queryset having been prepared with select_related/prefetch_related.
#
# THE REALISTIC REGRESSION SCENARIO:
# The original serializer only returned order id + date + total.
# A developer added `customer_name` and `items` fields using
# SerializerMethodFields without updating the viewset's queryset.
# This is the #1 real-world cause: someone adds a field to a serializer
# and doesn't realise the viewset needs to be updated too. It works in dev
# with 5 orders. It melts prod with 200.
#
# NOTE: We're keeping this class here for documentation purposes. The view
# lets you switch between buggy/fixed via ?version=buggy query param so you
# can measure with django-silk. See views.py.
# ============================================================

class OrderItemBuggySerializer(serializers.ModelSerializer):
    # Each call to .to_representation() will access item.product.name.
    # If the queryset doesn't have product pre-fetched, this is 1 query per item.
    product_name = serializers.CharField(source="product.name")

    class Meta:
        model = OrderItem
        fields = ["product_name", "quantity", "unit_price"]


class OrderSummaryBuggySerializer(serializers.ModelSerializer):
    """
    BUGGY: Two N+1 sources deliberately introduced.

    Source 1 — customer_name:
        `order.customer.name` hits the DB once per order because the queryset
        in the view does NOT call .select_related('customer').

    Source 2 — items field:
        `order.items.all()` (reverse FK) hits the DB once per order because
        the queryset does NOT call .prefetch_related('items__product').
        THEN inside OrderItemBuggySerializer, `item.product.name` hits the DB
        once per item because 'items__product' is not prefetched either.

    With 200 orders of ~4 items each:
        1 (orders list) + 200 (customers) + 200 (items per order) + 800 (products per item)
        = ~1,201 queries
    """

    customer_name = serializers.SerializerMethodField()
    total = serializers.SerializerMethodField()
    items = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = ["id", "created_at", "status", "customer_name", "total", "items"]

    def get_customer_name(self, obj):
        # BUG: obj.customer triggers a SELECT on customers table for every order.
        # Django cached this on the instance after the first access, but ONLY
        # if you're accessing the same instance multiple times. In a list
        # serializer, each obj is a fresh instance from the queryset → fresh DB hit.
        return obj.customer.name

    def get_total(self, obj):
        # BUG: obj.items.all() issues a fresh query per order.
        # Even if we'd already done obj.items.all() elsewhere, each .all() call
        # on an un-prefetched queryset re-hits the DB.
        total = Decimal("0.00")
        for item in obj.items.all():
            total += item.quantity * item.unit_price
        return str(total)

    def get_items(self, obj):
        # BUG: .all() again — another query per order.
        # Then inside, item.product.name — 1 more query per item.
        return OrderItemBuggySerializer(obj.items.all(), many=True).data


# ============================================================
# FIXED VERSION — collapses to 3 queries regardless of scale
# ============================================================

class OrderItemFixedSerializer(serializers.ModelSerializer):
    # Now safe: product was already fetched by prefetch_related('items__product')
    # in the view queryset. Accessing item.product here is a dict lookup, not a DB call.
    product_name = serializers.CharField(source="product.name")

    class Meta:
        model = OrderItem
        fields = ["product_name", "quantity", "unit_price"]


class OrderSummaryFixedSerializer(serializers.ModelSerializer):
    """
    FIXED: 3 queries total regardless of how many orders there are.

    Query 1: SELECT * FROM orders ORDER BY -created_at
             (with select_related → JOINs customers table in same query)
    Query 2: SELECT * FROM order_items WHERE order_id IN (1,2,...,N)
             (prefetch_related issues one IN query for all items)
    Query 3: SELECT * FROM products WHERE id IN (p1, p2, ..., pM)
             (prefetch_related('items__product') chains a second IN query for products)

    No matter if N=200 or N=2000, it's still 3 queries.
    The IN query for prefetch scales fine — Postgres handles IN with thousands of IDs.
    """

    # Use source= to access the pre-joined customer data.
    # This doesn't touch the DB because select_related already JOINed it.
    customer_name = serializers.CharField(source="customer.name", read_only=True)

    total = serializers.SerializerMethodField()
    items = OrderItemFixedSerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = ["id", "created_at", "status", "customer_name", "total", "items"]

    def get_total(self, obj):
        # obj.items.all() is safe here because prefetch_related has already
        # populated the _prefetched_objects_cache on this queryset.
        # Django's queryset.all() checks this cache first before hitting DB.
        # See django/db/models/query.py → QuerySet.__iter__ → self._fetch_all
        total = sum(item.quantity * item.unit_price for item in obj.items.all())
        return str(total)
