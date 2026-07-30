"""
Section 3 — Tenant context using contextvars.ContextVar.

============================================================
  WHY ContextVar AND NOT threading.local?
============================================================

threading.local stores one value per OS thread. In synchronous Django with
a standard WSGI server (gunicorn, uWSGI), each request runs in its own OS
thread, so threading.local "works" — Request A sets thread_local.tenant = A,
Request B (different thread) sets thread_local.tenant = B.

BUT it breaks in two common scenarios:

  1. Django async views (ASGI): Multiple coroutines can run interleaved on the
     SAME OS thread. asyncio.create_task() creates a new coroutine but it shares
     the thread. If Request A's coroutine sets thread_local.tenant = TenantA,
     then awaits (yielding control), Request B's coroutine can run on the same
     thread and reads thread_local.tenant = TenantA instead of TenantB. This is
     a silent data leak — no exception, wrong data returned.

  2. Greenlets (gevent workers in gunicorn): Same problem. Many greenlets share
     a thread; threading.local is greenlet-unsafe.

ContextVar solves this because each asyncio Task gets its OWN copy of the
context (Python's contextvars.copy_context() is called automatically when a
Task is created). The ContextVar's value is per-task, not per-thread. So even
when coroutines interleave on the same thread, their ContextVar values are
completely independent.

The Python docs put it plainly: ContextVar is "the recommended way to manage
context-local state in coroutines and other concurrent code."

RESETTING CONTEXT:
  We store the Token returned by ContextVar.set() and pass it to ContextVar.reset()
  in middleware's finally block. This is important: just setting the var to None
  would propagate that None to any child tasks spawned during the request
  (asyncio task inheritance). reset() restores the PREVIOUS value (usually
  empty/unset), which is the correct state for the next request on this worker.
============================================================
"""

from contextvars import ContextVar
from typing import Optional

# The single authoritative ContextVar for the current tenant.
# Module-level singleton — imported everywhere that needs the current tenant.
_current_tenant: ContextVar[Optional["Tenant"]] = ContextVar(
    "current_tenant", default=None
)


def get_current_tenant():
    """
    Return the Tenant object for the current request context.
    Returns None if no tenant has been set (e.g. management commands,
    Celery tasks that don't set tenant context).
    """
    return _current_tenant.get()


def set_tenant(tenant) -> object:
    """
    Set the current tenant. Returns a Token that MUST be passed to
    reset_tenant() to restore the previous context state.

    Usage (in middleware):
        token = set_tenant(tenant)
        try:
            response = get_response(request)
        finally:
            reset_tenant(token)
    """
    return _current_tenant.set(tenant)


def reset_tenant(token) -> None:
    """
    Reset the ContextVar to its state before set_tenant() was called.
    Must be called in a finally block to prevent context leaking to the
    next request handled by this worker/coroutine.
    """
    _current_tenant.reset(token)
