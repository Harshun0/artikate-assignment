"""
Section 3 Tests — Multi-tenant data isolation.

WHAT WE'RE PROVING:
  1. Positive: Tenant A's context only returns Tenant A's data.
  2. Negative (the IMPORTANT test): Tenant A's context returns ZERO of Tenant B's data.
  3. Safety: No context set → TenantNotSetError raised (not silent empty set, not all data).
  4. Context isolation: Setting tenant A in one context doesn't affect another context.

WHY THE NEGATIVE TEST MATTERS:
  Many tests only check that the right data IS returned. The dangerous failure
  mode is returning extra data (data from other tenants). Checking only the
  positive case would miss a bug where the filter is wrong but still returns
  the right tenant's data plus everyone else's.
"""

import pytest
from decimal import Decimal

from django.test import TestCase

from tenants.models import Tenant, TenantOrder
from tenants.managers import TenantNotSetError
from tenants.context import set_tenant, reset_tenant, get_current_tenant


@pytest.mark.django_db
class TestTenantIsolation(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.tenant_a = Tenant.objects.create(name="Acme Corp", subdomain="acme")
        cls.tenant_b = Tenant.objects.create(name="Globex Corp", subdomain="globex")

        # Create 3 orders for Tenant A and 2 for Tenant B using unscoped manager
        # (we can't use TenantOrder.objects here — no context set yet)
        cls.orders_a = TenantOrder.unscoped.bulk_create([
            TenantOrder(tenant=cls.tenant_a, description=f"Acme Order {i}", amount=Decimal("100.00"))
            for i in range(3)
        ])
        cls.orders_b = TenantOrder.unscoped.bulk_create([
            TenantOrder(tenant=cls.tenant_b, description=f"Globex Order {i}", amount=Decimal("200.00"))
            for i in range(2)
        ])

    # -------------------------------------------------------------------------
    # Positive test: Tenant A sees only Tenant A's data
    # -------------------------------------------------------------------------
    def test_tenant_a_sees_own_orders(self):
        token = set_tenant(self.tenant_a)
        try:
            orders = list(TenantOrder.objects.all())
            assert len(orders) == 3, f"Expected 3 orders for Tenant A, got {len(orders)}"
            for order in orders:
                assert order.tenant_id == self.tenant_a.id, (
                    f"Tenant A query returned order belonging to tenant {order.tenant_id}"
                )
        finally:
            reset_tenant(token)

    # -------------------------------------------------------------------------
    # NEGATIVE TEST: Tenant A sees ZERO of Tenant B's rows
    # -------------------------------------------------------------------------
    def test_tenant_a_sees_zero_tenant_b_rows(self):
        """
        This is the critical isolation test. We explicitly check that no
        Tenant B rows appear in Tenant A's query.
        Failing this test means data is leaking across tenant boundaries.
        """
        token = set_tenant(self.tenant_a)
        try:
            orders = list(TenantOrder.objects.all())
            tenant_b_ids = {o.id for o in self.orders_b}
            leaked_orders = [o for o in orders if o.id in tenant_b_ids]
            assert len(leaked_orders) == 0, (
                f"ISOLATION FAILURE: {len(leaked_orders)} Tenant B orders appeared "
                f"in Tenant A's query. IDs: {[o.id for o in leaked_orders]}"
            )
        finally:
            reset_tenant(token)

    def test_tenant_b_sees_only_own_orders(self):
        """Mirror of the positive test for Tenant B."""
        token = set_tenant(self.tenant_b)
        try:
            orders = list(TenantOrder.objects.all())
            assert len(orders) == 2
            for order in orders:
                assert order.tenant_id == self.tenant_b.id
        finally:
            reset_tenant(token)

    def test_tenant_b_sees_zero_tenant_a_rows(self):
        """Negative test mirrored for Tenant B."""
        token = set_tenant(self.tenant_b)
        try:
            orders = list(TenantOrder.objects.all())
            tenant_a_ids = {o.id for o in self.orders_a}
            leaked = [o for o in orders if o.id in tenant_a_ids]
            assert len(leaked) == 0, (
                f"ISOLATION FAILURE: {len(leaked)} Tenant A orders appeared in Tenant B's query."
            )
        finally:
            reset_tenant(token)

    # -------------------------------------------------------------------------
    # Safety test: No context → raises TenantNotSetError
    # -------------------------------------------------------------------------
    def test_no_context_raises_error_not_empty_queryset(self):
        """
        Without setting a tenant context, querying must raise TenantNotSetError.
        If it returned an empty queryset instead, a management command that
        forgets to set context would silently process zero records — dangerous.
        """
        # Ensure no tenant is currently set (reset to clean state)
        current = get_current_tenant()
        assert current is None, "Test setup error: tenant was already set"

        with pytest.raises(TenantNotSetError) as exc_info:
            list(TenantOrder.objects.all())

        assert "No tenant is set" in str(exc_info.value), (
            "TenantNotSetError should have a clear message about missing context"
        )

    def test_no_context_does_not_return_all_tenants_data(self):
        """
        Specifically assert that no-context does NOT silently return all rows.
        This would be the worst possible failure mode.
        """
        with pytest.raises(TenantNotSetError):
            # This must raise, never return data
            qs = list(TenantOrder.objects.all())
            # If we somehow get here, fail loudly
            pytest.fail(
                f"CRITICAL: No-context query returned {len(qs)} rows instead of raising. "
                "This means ALL tenant data is accessible without authentication."
            )

    # -------------------------------------------------------------------------
    # Context isolation: Setting tenant in one scope doesn't bleed
    # -------------------------------------------------------------------------
    def test_context_resets_after_token_reset(self):
        """
        After reset_tenant(token), the ContextVar should return to None.
        This simulates what middleware does at the end of each request.
        """
        assert get_current_tenant() is None

        token = set_tenant(self.tenant_a)
        assert get_current_tenant() == self.tenant_a

        reset_tenant(token)
        assert get_current_tenant() is None, (
            "After reset_tenant(), context should be None. "
            "If it's not, the next request on this worker would inherit Tenant A's context."
        )

    def test_nested_contexts_restore_correctly(self):
        """
        Nested set/reset should restore outer context correctly.
        This matters for any code that temporarily switches tenant (e.g. admin tooling).
        """
        outer_token = set_tenant(self.tenant_a)
        assert get_current_tenant() == self.tenant_a

        inner_token = set_tenant(self.tenant_b)
        assert get_current_tenant() == self.tenant_b

        reset_tenant(inner_token)
        assert get_current_tenant() == self.tenant_a, (
            "After resetting inner context, outer Tenant A context should be restored."
        )

        reset_tenant(outer_token)
        assert get_current_tenant() is None

    def test_unscoped_manager_bypasses_filter(self):
        """
        TenantOrder.unscoped should return all rows regardless of context.
        This is needed for admin, analytics, and management commands.
        """
        # No context set — unscoped should still work
        all_orders = list(TenantOrder.unscoped.all())
        assert len(all_orders) == 5, (
            f"unscoped manager should return all 5 orders, got {len(all_orders)}"
        )
