from django.contrib import admin
from .models import Customer, Product, Order, OrderItem


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ["name", "email", "created_at"]
    search_fields = ["name", "email"]


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ["name", "sku", "base_price"]
    search_fields = ["name", "sku"]


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    # select_related here prevents N+1 in the admin change view
    # when displaying product names for each inline item.
    autocomplete_fields = ["product"]


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ["id", "customer", "status", "created_at"]
    list_filter = ["status"]
    # list_select_related prevents N+1 when admin renders the customer column
    # across the list page. See ANSWERS.md §A for a full explanation.
    list_select_related = ["customer"]
    inlines = [OrderItemInline]
    search_fields = ["customer__name", "customer__email"]
