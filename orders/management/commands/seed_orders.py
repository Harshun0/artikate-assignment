"""
Management command: python manage.py seed_orders

Creates enough data to make the N+1 bug measurable:
  - 1 Customer ("Alice Seed")
  - 10 Products
  - 200 Orders, each with 3–5 random items
  - Total OrderItems: ~800

With the buggy serializer, this generates ~1,200 queries.
With the fixed serializer, this generates 3 queries.

Running twice is safe — we check for existence before creating.
"""

import random
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from orders.models import Customer, Product, Order, OrderItem


PRODUCT_DATA = [
    ("Laptop Pro 15", "SKU-LAPTOP-001", "1299.99"),
    ("Wireless Mouse", "SKU-MOUSE-002", "29.99"),
    ("USB-C Hub", "SKU-USBHUB-003", "49.99"),
    ("Mechanical Keyboard", "SKU-KEYB-004", "149.99"),
    ("27\" Monitor", "SKU-MON-005", "399.99"),
    ("Webcam HD", "SKU-CAM-006", "89.99"),
    ("Noise-Cancel Headset", "SKU-HEAD-007", "199.99"),
    ("Desk Lamp LED", "SKU-LAMP-008", "39.99"),
    ("Standing Desk Mat", "SKU-MAT-009", "34.99"),
    ("Cable Management Kit", "SKU-CABLE-010", "14.99"),
]

ORDER_COUNT = 200
ITEMS_PER_ORDER_MIN = 3
ITEMS_PER_ORDER_MAX = 5


class Command(BaseCommand):
    help = "Seed the database with orders data for Section 1 N+1 demonstration."

    def add_arguments(self, parser):
        parser.add_argument(
            "--clear",
            action="store_true",
            help="Delete all existing orders/items before seeding.",
        )

    def handle(self, *args, **options):
        if options["clear"]:
            self.stdout.write("Clearing existing data...")
            OrderItem.objects.all().delete()
            Order.objects.all().delete()
            Customer.objects.filter(email="alice@seed.example").delete()
            Product.objects.filter(sku__startswith="SKU-").delete()

        with transaction.atomic():
            # Create customer (idempotent)
            customer, created = Customer.objects.get_or_create(
                email="alice@seed.example",
                defaults={"name": "Alice Seed"},
            )
            if created:
                self.stdout.write(f"  Created customer: {customer.name}")
            else:
                self.stdout.write(f"  Customer already exists: {customer.name}")

            # Create products (idempotent)
            products = []
            for name, sku, price in PRODUCT_DATA:
                product, _ = Product.objects.get_or_create(
                    sku=sku,
                    defaults={"name": name, "base_price": Decimal(price)},
                )
                products.append(product)
            self.stdout.write(f"  Ensured {len(products)} products exist.")

            # Check how many orders already exist for this customer
            existing_order_count = Order.objects.filter(customer=customer).count()
            orders_to_create = max(0, ORDER_COUNT - existing_order_count)

            if orders_to_create == 0:
                self.stdout.write(
                    self.style.WARNING(
                        f"  Already have {existing_order_count} orders. Use --clear to reset."
                    )
                )
                return

            self.stdout.write(f"  Creating {orders_to_create} orders...")

            # Bulk-create orders for performance
            orders = Order.objects.bulk_create([
                Order(customer=customer, status="confirmed")
                for _ in range(orders_to_create)
            ])

            # Bulk-create items
            items = []
            for order in orders:
                num_items = random.randint(ITEMS_PER_ORDER_MIN, ITEMS_PER_ORDER_MAX)
                selected_products = random.sample(products, num_items)
                for product in selected_products:
                    items.append(
                        OrderItem(
                            order=order,
                            product=product,
                            quantity=random.randint(1, 5),
                            unit_price=product.base_price,
                        )
                    )

            OrderItem.objects.bulk_create(items)

            self.stdout.write(
                self.style.SUCCESS(
                    f"\n  Done! Created {orders_to_create} orders with {len(items)} items.\n"
                    f"  Total orders for {customer.name}: "
                    f"{Order.objects.filter(customer=customer).count()}\n\n"
                    f"  Now hit:\n"
                    f"    GET /api/orders/summary/?version=buggy   (expect ~1,200 queries in silk)\n"
                    f"    GET /api/orders/summary/                 (expect 3 queries in silk)\n"
                    f"    Open /silk/ to compare."
                )
            )
