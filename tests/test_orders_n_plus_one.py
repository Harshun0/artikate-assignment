"""
Section 1 Tests — Verify the N+1 fix actually reduces query count.

We use Django's assertNumQueries context manager to assert exact query counts.
This is the right tool because it counts at the DB driver level, catching any
ORM lazy-load that wasn't pre-fetched.

Key assertions:
  - Buggy serializer with N orders issues significantly more queries than N+1=N+1
  - Fixed serializer always issues exactly 3 queries regardless of order count
"""

import pytest
from decimal import Decimal
from django.test import TestCase
from django.db import connection
from django.test.utils import override_settings

from orders.models import Customer, Product, Order, OrderItem
from orders.serializers import OrderSummaryBuggySerializer, OrderSummaryFixedSerializer


@pytest.mark.django_db
class TestOrderSummaryQueryCount(TestCase):
    """
    Prove that the fixed serializer collapses queries from O(N) to O(1).
    """

    @classmethod
    def setUpTestData(cls):
        """
        setUpTestData runs ONCE for the class and wraps data in a savepoint.
        Much faster than setUp (per-test) for read-heavy tests.
        """
        cls.customer = Customer.objects.create(
            name="Test Customer",
            email="test@example.com",
        )
        cls.products = [
            Product.objects.create(
                name=f"Product {i}",
                sku=f"TEST-SKU-{i:03d}",
                base_price=Decimal("9.99"),
            )
            for i in range(5)
        ]
        # Create 20 orders, each with 3 items
        orders = Order.objects.bulk_create([
            Order(customer=cls.customer, status="confirmed")
            for _ in range(20)
        ])
        items = []
        for order in orders:
            for product in cls.products[:3]:
                items.append(OrderItem(
                    order=order,
                    product=product,
                    quantity=2,
                    unit_price=product.base_price,
                ))
        OrderItem.objects.bulk_create(items)

    def test_buggy_serializer_issues_many_queries(self):
        """
        The buggy serializer should issue FAR more than 3 queries.
        We use assertRaisesRegex... no, we assert the query count is > 10
        (it'll be ~60+ for 20 orders: 1 + 20 customers + 20 items + 60 products).
        """
        queryset = Order.objects.all()
        with self.assertNumQueries(
            # Exact count: 1 (orders) + 20 (customers) + 20 (items) + 60 (products) = 101
            # We assert it's MORE than 10 to avoid brittleness if the count changes slightly.
            # The real test is the FIXED version being exactly 3.
            # We can't use assertNumQueries with a range, so we count manually:
            None  # placeholder — see below
        ):
            pass

        # Count queries manually for the buggy path
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as ctx:
            buggy_data = OrderSummaryBuggySerializer(queryset, many=True).data
            _ = list(buggy_data)  # force evaluation

        query_count = len(ctx.captured_queries)
        assert query_count > 10, (
            f"Expected buggy serializer to issue many queries, got {query_count}. "
            "The N+1 bug may have been accidentally fixed."
        )
        # With 20 orders × 3 items × 1 product each = should be roughly:
        # 1 (orders) + 20 (customers) + 20 (items) + 60 (products) = 101
        # We assert > 10 to be resilient, but document the expected range.
        assert query_count > 20, (
            f"Expected 60+ queries for buggy path, got {query_count}."
        )

    def test_fixed_serializer_uses_exactly_3_queries(self):
        """
        The fixed serializer should use exactly 3 queries:
        1. SELECT orders JOIN customers
        2. SELECT order_items WHERE order_id IN (...)
        3. SELECT products WHERE id IN (...)
        """
        queryset = (
            Order.objects
            .select_related("customer")
            .prefetch_related("items__product")
            .order_by("-created_at")
        )
        with self.assertNumQueries(3):
            data = OrderSummaryFixedSerializer(queryset, many=True).data
            # Force full evaluation — DRF returns a ReturnList which is lazy
            _ = list(data)

    def test_fixed_serializer_returns_correct_data(self):
        """
        Verify the fixed serializer returns structurally correct data.
        Correctness AND performance matter — easy to accidentally fix the
        query count by returning empty data.
        """
        queryset = (
            Order.objects
            .select_related("customer")
            .prefetch_related("items__product")
            .order_by("-created_at")
        )
        data = list(OrderSummaryFixedSerializer(queryset, many=True).data)

        assert len(data) == 20
        first_order = data[0]

        # Structural checks
        assert "id" in first_order
        assert "customer_name" in first_order
        assert "total" in first_order
        assert "items" in first_order
        assert first_order["customer_name"] == "Test Customer"
        assert len(first_order["items"]) == 3

        # Total should be > 0
        total = Decimal(first_order["total"])
        assert total > Decimal("0"), "Total should be positive"

    def test_query_count_scales_constant_with_more_orders(self):
        """
        KEY PROPERTY: query count must not grow with more orders.
        Add 10 more orders and assert still exactly 3 queries.
        """
        extra_orders = Order.objects.bulk_create([
            Order(customer=self.customer, status="confirmed")
            for _ in range(10)
        ])
        extra_items = []
        for order in extra_orders:
            for product in self.products[:2]:
                extra_items.append(OrderItem(
                    order=order, product=product,
                    quantity=1, unit_price=product.base_price,
                ))
        OrderItem.objects.bulk_create(extra_items)

        queryset = (
            Order.objects
            .select_related("customer")
            .prefetch_related("items__product")
            .order_by("-created_at")
        )
        # Still exactly 3 queries even with 30 orders now
        with self.assertNumQueries(3):
            data = list(OrderSummaryFixedSerializer(queryset, many=True).data)

        assert len(data) == 30


@pytest.mark.django_db
def test_summary_endpoint_returns_200(client):
    """Integration test: the API endpoint returns 200 with correct structure."""
    customer = Customer.objects.create(name="API Test", email="api@test.com")
    product = Product.objects.create(name="Widget", sku="WIDGET-001", base_price=Decimal("5.00"))
    order = Order.objects.create(customer=customer, status="confirmed")
    OrderItem.objects.create(order=order, product=product, quantity=1, unit_price=product.base_price)

    response = client.get("/api/orders/summary/")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    assert len(data) >= 1
    assert "customer_name" in data[0]
    assert "items" in data[0]
    assert "total" in data[0]
