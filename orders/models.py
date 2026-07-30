"""
Section 1 — Data models.

Relationships:
  Customer ──< Order ──< OrderItem >── Product

A Customer has many Orders.
An Order has many OrderItems.
Each OrderItem references one Product (and carries quantity + price snapshot).

WHY snapshot price on OrderItem instead of using Product.price?
  Product prices change over time. If you point at the live price, historical
  order totals drift. Snapshotting at order-creation time is standard practice
  (it's also what Stripe does with line items).
"""

from django.db import models


class Customer(models.Model):
    name = models.CharField(max_length=255)
    email = models.EmailField(unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # Explicit ordering means every queryset on this model appends
        # ORDER BY created_at. This is fine at small scale, but note:
        # at 500k+ rows, unless created_at is indexed, this is a seq scan.
        # At this scale it's fine; see ANSWERS.md §A for the admin concern.
        ordering = ["created_at"]

    def __str__(self):
        return self.name


class Product(models.Model):
    name = models.CharField(max_length=255)
    sku = models.CharField(max_length=100, unique=True)
    base_price = models.DecimalField(max_digits=10, decimal_places=2)

    def __str__(self):
        return f"{self.name} ({self.sku})"


class Order(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("confirmed", "Confirmed"),
        ("shipped", "Shipped"),
        ("delivered", "Delivered"),
        ("cancelled", "Cancelled"),
    ]

    customer = models.ForeignKey(
        Customer,
        on_delete=models.PROTECT,  # PROTECT: don't cascade-delete orders if customer deleted
        related_name="orders",
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        # WHY index on customer + created_at together?
        # The summary endpoint queries orders per customer, sorted by date.
        # A composite index (customer_id, created_at) means Postgres can
        # satisfy WHERE customer_id=X ORDER BY created_at with a single
        # index scan instead of sort + filter separately.
        indexes = [
            models.Index(fields=["customer", "created_at"], name="order_customer_date_idx"),
        ]
        ordering = ["-created_at"]

    def __str__(self):
        return f"Order #{self.pk} — {self.customer}"


class OrderItem(models.Model):
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,  # CASCADE: items are meaningless without their order
        related_name="items",      # named 'items' not 'orderitem_set' — cleaner API
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,  # PROTECT: don't silently destroy order history
        related_name="order_items",
    )
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)  # snapshot

    def __str__(self):
        return f"{self.quantity}x {self.product.name} on Order #{self.order_id}"

    @property
    def line_total(self):
        return self.quantity * self.unit_price
