"""
Section 3 — TenantManager: auto-filters querysets by current tenant.

WHY fail CLOSED (raise an error when no tenant is set)?

Two options:
  Option A — return .none() silently
  Option B — raise TenantNotSetError

We choose Option B (raise). Here's why:

  Return .none() is safer for accidental data leaks (can't leak data that
  doesn't exist), but it silently breaks application logic. If a management
  command forgets to set context and iterates over TenantOrder.objects.all(),
  it gets an empty queryset and does nothing — with no error logged, no
  alerting, and a confusing bug that's hard to trace.

  Raise TenantNotSetError surfaces the mistake immediately with a clear message.
  This is the "fail loudly" principle: errors should not pass silently.
  The developer sees the exception on the first test run and knows exactly
  what they forgot.

  The only place where .none() might be preferred is in read-heavy admin views
  where a missing tenant should show an empty page rather than a 500 error.
  For those, use TenantOrder.unscoped or explicitly wrap with a try/except.

  Interview talking point: this is the same philosophy as Python's
  "explicit is better than implicit" and the Rust model where you must
  handle Option/Result rather than getting silent nulls.
"""

from django.db import models


class TenantNotSetError(Exception):
    """Raised when a TenantManager query is attempted without an active tenant context."""
    pass


class TenantManager(models.Manager):
    """
    Custom manager that scopes all queries to the current tenant.

    Usage:
        class MyModel(models.Model):
            tenant = models.ForeignKey(Tenant, ...)
            objects = TenantManager()     # scoped (use in request handlers)
            unscoped = models.Manager()   # unscoped (use in admin/management)
    """

    def get_queryset(self):
        # Import here to avoid circular imports (models → managers → context → models).
        from .context import get_current_tenant

        tenant = get_current_tenant()

        if tenant is None:
            # FAIL CLOSED: no tenant in context → raise immediately.
            # See module docstring for the rationale.
            raise TenantNotSetError(
                "No tenant is set in the current context. "
                "All TenantManager queries require an active tenant. "
                "In request handlers, ensure TenantMiddleware is installed. "
                "In management commands or tests, use set_tenant(tenant) explicitly."
            )

        return super().get_queryset().filter(tenant=tenant)
