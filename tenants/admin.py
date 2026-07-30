from django.contrib import admin
from .models import Tenant, TenantOrder


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    list_display = ["name", "subdomain", "is_active", "created_at"]
    list_filter = ["is_active"]
    search_fields = ["name", "subdomain"]


@admin.register(TenantOrder)
class TenantOrderAdmin(admin.ModelAdmin):
    # Use unscoped manager in admin — admin operates outside request context.
    # If we used the default (scoped) manager, admin would raise TenantNotSetError.
    def get_queryset(self, request):
        return self.model.unscoped.all()

    list_display = ["id", "tenant", "description", "amount", "created_at"]
    list_select_related = ["tenant"]
    list_filter = ["tenant"]
