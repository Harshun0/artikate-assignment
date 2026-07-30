"""
Section 2 — Celery task: send_transactional_email

Key design decisions explained inline:

1. RETRY WITH EXPONENTIAL BACKOFF
   autoretry_for=(Exception,) — catch any exception and retry automatically.
   retry_backoff=True         — double the wait each retry: 1s, 2s, 4s, 8s...
   retry_backoff_max=300      — cap at 5 minutes so we don't wait hours.
   max_retries=5              — after 5 retries, give up and dead-letter.
   retry_jitter=True          — add random jitter so 10 workers retrying at
                                 the same time don't all wake up simultaneously
                                 and hammer the email provider (thundering herd).

2. DEAD-LETTER ON FINAL FAILURE
   We subclass Task and override on_failure(). Celery calls on_failure() only
   when all retries are exhausted. We write the failed job to FailedJob so it's
   durable, queryable, and actionable by operations staff.

   WHY subclass Task instead of using a signal?
   The on_failure signal fires for EVERY failure, including retried ones.
   The on_failure() method on a Task subclass fires only after the FINAL failure
   (i.e. when max_retries is exhausted and Celery won't retry again). That's
   exactly when we want to dead-letter — not on every attempt.

3. IDEMPOTENCY
   The email is identified by (order_id, email_type). Before sending, we check
   whether we've already recorded a successful send. This is essential because:
   - acks_late=True means the task can be re-delivered after a SIGKILL.
   - If the task sends the email and then the worker dies before acking,
     the broker re-delivers it. Without idempotency, the user gets 2 emails.
   The idempotency key is stored in the EmailSendLog model. If a record exists
   and status='sent', we skip the send. This is exactly the same pattern Stripe
   uses for idempotency keys on payment API calls.

4. RATE LIMITING WITHOUT SLEEP
   We use our Redis sliding-window rate limiter. If the limit is hit, we call
   self.retry(countdown=X) which re-queues the task to run X seconds later.
   The worker is NOT blocked — it moves on to other tasks immediately.
   Using time.sleep() would block the entire worker process/thread, starving
   other tasks in the queue.
"""

import logging

from celery import Task
from celery import shared_task
from django.utils import timezone

from .rate_limiter import check_rate_limit

logger = logging.getLogger(__name__)

# Rate limit config: 200 emails per 60 seconds
RATE_LIMIT_IDENTIFIER = "transactional_email"
RATE_LIMIT_MAX = 200
RATE_LIMIT_WINDOW = 60  # seconds
RATE_LIMIT_RETRY_COUNTDOWN = 5  # seconds to wait before re-queuing a throttled task


class EmailTask(Task):
    """
    Custom Task base class that writes to the dead-letter table (FailedJob)
    when all retries are exhausted.

    WHY a Task subclass vs a signal:
    Celery's task_failure signal fires on EVERY failure, including intermediate
    ones that will be retried. We only want to dead-letter after the FINAL failure.
    Overriding on_failure() on a Task subclass is the correct Celery pattern:
    it runs only when Celery has given up (max_retries exhausted) and won't retry.

    The `abstract = True` declaration means this class itself is not registered
    as a task — only subclasses created by @app.task(base=EmailTask) are.
    """

    abstract = True

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        """
        Called by Celery ONLY after all retries are exhausted.
        `einfo` is a Celery ExceptionInfo object with the traceback.
        """
        from .models import FailedJob

        order_id = args[0] if args else kwargs.get("order_id", "unknown")
        email_type = args[1] if len(args) > 1 else kwargs.get("email_type", "unknown")

        try:
            FailedJob.objects.get_or_create(
                task_id=task_id,
                defaults={
                    "task_name": self.name,
                    "args": list(args),
                    "kwargs": kwargs,
                    "error": str(exc),
                },
            )
            logger.error(
                "Task dead-lettered after max retries: task_id=%s order_id=%s "
                "email_type=%s error=%s",
                task_id, order_id, email_type, exc,
            )
        except Exception as db_exc:
            # If DB write fails, log loudly — silent data loss is unacceptable.
            logger.critical(
                "CRITICAL: Could not write dead-letter record for task_id=%s: %s",
                task_id, db_exc,
            )

        # Always call super() — other base classes may have on_failure logic.
        super().on_failure(exc, task_id, args, kwargs, einfo)


@shared_task(
    bind=True,                        # gives access to self (the task instance)
    base=EmailTask,                   # use our subclass for on_failure dead-lettering
    name="notifications.tasks.send_transactional_email",
    max_retries=5,
    autoretry_for=(Exception,),       # auto-retry on any exception
    retry_backoff=True,               # exponential backoff: 1s, 2s, 4s, 8s, 16s
    retry_backoff_max=300,            # cap at 5 minutes
    retry_jitter=True,                # randomise ±50% to avoid thundering herd
    # acks_late: acknowledge AFTER the task completes, not when picked up.
    # If the worker is SIGKILL'd mid-task, the message is re-delivered.
    # This gives at-least-once delivery. Idempotency (below) handles the rest.
    acks_late=True,
    # reject_on_worker_lost: NACK the message (not ACK) if the worker process
    # dies unexpectedly. Without this, a dead worker would silently ACK and the
    # message would be lost from the queue.
    reject_on_worker_lost=True,
)
def send_transactional_email(self, order_id: int, email_type: str):
    """
    Send a transactional email for the given order.

    Args:
        order_id:   Primary key of the Order to email about.
        email_type: One of 'confirmation', 'shipped', 'delivered', 'refund'.
    """
    # --- Step 1: Rate limit check -------------------------------------------
    allowed, count, cap = check_rate_limit(
        identifier=RATE_LIMIT_IDENTIFIER,
        limit=RATE_LIMIT_MAX,
        window_seconds=RATE_LIMIT_WINDOW,
    )

    if not allowed:
        logger.info(
            "Rate limit hit (%d/%d). Re-queuing task for order_id=%d in %ds.",
            count, cap, order_id, RATE_LIMIT_RETRY_COUNTDOWN,
        )
        # self.retry() raises celery.exceptions.Retry — Celery catches it and
        # re-queues the task with the given countdown delay.
        # max_retries=None here so rate-limit retries don't burn the failure budget.
        # Only actual send failures count against max_retries=5.
        raise self.retry(countdown=RATE_LIMIT_RETRY_COUNTDOWN, max_retries=None)

    # --- Step 2: Idempotency check ------------------------------------------
    # Import here to avoid circular import at module load time.
    from .models import EmailSendLog

    log, created = EmailSendLog.objects.get_or_create(
        order_id=order_id,
        email_type=email_type,
        defaults={"status": "pending", "task_id": self.request.id},
    )

    if not created and log.status == "sent":
        # Already sent — this is a re-delivery after a worker crash.
        # Do NOT send again.
        logger.info(
            "Duplicate delivery detected for order_id=%d email_type=%s — skipping.",
            order_id, email_type,
        )
        return {"status": "duplicate_skipped", "order_id": order_id}

    # --- Step 3: Send the email ---------------------------------------------
    try:
        _do_send(order_id=order_id, email_type=email_type)
        log.status = "sent"
        log.sent_at = timezone.now()
        log.save(update_fields=["status", "sent_at"])
        logger.info("Email sent: order_id=%d type=%s", order_id, email_type)
        return {"status": "sent", "order_id": order_id, "email_type": email_type}

    except Exception as exc:
        log.status = "failed"
        log.save(update_fields=["status"])
        logger.warning(
            "Email send failed (will retry): order_id=%d type=%s error=%s",
            order_id, email_type, exc,
        )
        raise  # autoretry_for picks this up and retries with backoff


def _do_send(order_id: int, email_type: str) -> None:
    """
    Stub for the actual email send.

    In production: call Sendgrid/SES SDK here.
    Kept as a separate function so tests can mock JUST this function
    without affecting any of the retry/rate-limit/idempotency logic.
    """
    logger.debug("_do_send called: order_id=%d email_type=%s", order_id, email_type)
    # No-op intentionally — override in tests via:
    #   with patch("notifications.tasks._do_send", ...) as mock_send:
