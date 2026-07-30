from django.contrib import admin
from .models import FailedJob, EmailSendLog


@admin.register(FailedJob)
class FailedJobAdmin(admin.ModelAdmin):
    list_display = ["task_id", "task_name", "failed_at", "retried"]
    list_filter = ["retried", "task_name"]
    readonly_fields = ["task_id", "task_name", "args", "kwargs", "error", "failed_at"]
    search_fields = ["task_id", "error"]
    actions = ["mark_retried"]

    @admin.action(description="Mark selected jobs as retried")
    def mark_retried(self, request, queryset):
        queryset.update(retried=True)


@admin.register(EmailSendLog)
class EmailSendLogAdmin(admin.ModelAdmin):
    list_display = ["order_id", "email_type", "status", "sent_at", "created_at"]
    list_filter = ["status", "email_type"]
    search_fields = ["order_id", "task_id"]
