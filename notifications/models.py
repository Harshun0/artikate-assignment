"""
Section 2 — Notification models.

FailedJob: Dead-letter table for Celery tasks that exhaust all retries.
EmailSendLog: Idempotency log — records whether an email was successfully sent
              so that re-delivered tasks (after worker SIGKILL) don't double-send.
"""

from django.db import models


class FailedJob(models.Model):
    """
    Dead-letter record. Written by the Celery task's on_failure callback
    after all retries are exhausted.

    Why a DB table vs a Redis list?
      DB tables are durable (survive Redis restarts), queryable via SQL/ORM,
      and can be monitored via Django admin + alerts on FailedJob.objects.count().
      A Redis list would be faster to write but harder to inspect operationally
      and vulnerable to eviction under memory pressure.
    """

    task_id = models.CharField(max_length=255, unique=True, db_index=True)
    task_name = models.CharField(max_length=255)
    args = models.JSONField(default=list)
    kwargs = models.JSONField(default=dict)
    error = models.TextField()
    failed_at = models.DateTimeField(auto_now_add=True)
    # retried: set to True by an operator after manually replaying the job.
    retried = models.BooleanField(default=False)

    class Meta:
        ordering = ["-failed_at"]
        verbose_name = "Failed Job"
        verbose_name_plural = "Failed Jobs"

    def __str__(self):
        return f"[FAILED] {self.task_name} @ {self.failed_at.isoformat()}"


class EmailSendLog(models.Model):
    """
    Idempotency log for transactional emails.

    WHY needed:
      Celery's acks_late=True means a task can be delivered MORE than once if
      the worker crashes after the email is sent but before the ack reaches
      the broker. Without this record, the re-delivered task would send a
      duplicate email to the user.

      Before sending, the task checks:
        EmailSendLog.objects.get_or_create(order_id=X, email_type=Y)
      If status='sent', it skips the send and returns immediately.
      This is the same pattern as Stripe's idempotency keys for payments.

    Unique constraint on (order_id, email_type) ensures at-most-one send record.
    """

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("sent", "Sent"),
        ("failed", "Failed"),
    ]

    order_id = models.IntegerField(db_index=True)
    email_type = models.CharField(max_length=50)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    task_id = models.CharField(max_length=255, null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("order_id", "email_type")]
        verbose_name = "Email Send Log"
        verbose_name_plural = "Email Send Logs"

    def __str__(self):
        return f"Email[{self.email_type}] for order #{self.order_id}: {self.status}"
