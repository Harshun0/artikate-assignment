"""
Section 3 — Multi-tenant models.

Design: each model that needs tenant isolation carries a FK to Tenant.
The TenantManager auto-filters by the current tenant from a ContextVar,
so developers never have to remember to add .filter(tenant=current_tenant).

WHY a shared schema (one DB, tenant FK on every table) vs separate schemas?
  - Shared schema is simpler operationally: one migration, one DB backup,
    one connection pool. The isolation is enforced in the application layer.
  - Separate schemas (e.g. django-tenants) give harder isolation but require
    routing connections per schema, schema-per-migration, and are much harder
    to query across tenants.
  - For this assessment, shared schema + application-layer isolation is the
    right trade-off. The TenantManager makes isolation automatic so there's
    no manual filter scattered across views.

The trade-off to mention in an interview:
  Shared schema means one query with wrong context leaks all tenant data.
  Separate schemas means a wrong connection string leaks all tenant data.
  Neither is "safe by construction" — defence in depth (middleware, manager,
  and tests) is what matters. The test suite in tests/test_tenant_isolation.py
  explicitly proves the negative case.
"""

from django.db import models
from .managers import TenantManager


class Tenant(models.Model):
    """Represents an organisation / client that has data in this system."""
    name = models.CharField(max_length=255)
    subdomain = models.SlugField(unique=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"{self.name} ({self.subdomain})"


class TenantOrder(models.Model):
    """
    Demo model to prove tenant isolation.
    In a real app, you'd add `tenant` FK to the core Order model.
    We keep it separate here to avoid coupling Section 1 models to Section 3.
    """
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        related_name="tenant_orders",
    )
    description = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    # Use TenantManager as the default manager.
    # This means TenantOrder.objects.all() automatically filters by current tenant.
    objects = TenantManager()

    # Keep an unfiltered manager for admin and cross-tenant ops (migrations, analytics).
    # WARNING: never use this in request handlers. It's for internal/admin use only.
    # Named 'unscoped' rather than 'unfiltered' to make its danger legible in code review.
    unscoped = models.Manager()

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"TenantOrder #{self.pk} [{self.tenant.subdomain}]"
