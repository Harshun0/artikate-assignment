"""
Section 2 — Sliding-window rate limiter backed by Redis.

============================================================
  WHY A LUA SCRIPT? (ATOMICITY)
============================================================

The naive approach is:
    count = redis.zcard(key)
    if count < limit:
        redis.zadd(key, {token: now})
        return True  # allowed
    return False  # rate limited

This has a classic TOCTOU (Time-of-Check-Time-of-Use) race condition:
    - Worker A: zcard → 99 (under limit of 100)
    - Worker B: zcard → 99 (under limit of 100)
    - Worker A: zadd  → 100 ✓
    - Worker B: zadd  → 101 ✗ (we just exceeded the limit)

With 20 concurrent Celery workers all checking at the same millisecond,
you'd routinely burst 2x the intended limit.

A Lua script runs atomically on the Redis server — no other command can
interleave between the steps. Redis is single-threaded for command execution,
so while the Lua script runs, no other client can execute commands.
This gives us CAS (compare-and-set) semantics without a separate WATCH/MULTI/EXEC
transaction (which would require round-trips and retry logic on the client).

============================================================
  SLIDING WINDOW vs FIXED WINDOW
============================================================

Fixed window: bucket time into 1-minute slots. "Max 200 requests per minute."
  Problem: at 12:00:59 you can send 200. At 12:01:01 you can send 200 more.
  In 2 seconds you've sent 400 — 2x the stated limit. This is the boundary burst.
  See DESIGN.md §2 for the numerical example.

Sliding window (what we implement):
  At any point in time T, count requests in [T - window_seconds, T].
  No boundary to exploit. The window slides with every new request.

  Stored as a Redis sorted set:
    key  = rate_limit:<identifier>
    member = unique token (uuid or timestamp)
    score  = unix timestamp in milliseconds (used for range queries)

  Algorithm per call:
    1. Remove members older than (now - window_ms)  → ZREMRANGEBYSCORE
    2. Count remaining members                       → ZCARD
    3. If count < limit: add this request            → ZADD
    4. Set TTL on the key to avoid memory leak       → EXPIRE

============================================================
  FAIL BEHAVIOUR WHEN REDIS IS UNAVAILABLE
============================================================

If Redis is down, the Lua script will raise a ConnectionError.
We deliberately FAIL CLOSED: we treat "cannot check limit" as "limit exceeded"
and re-queue the task rather than sending email without rate-limit checking.

WHY fail closed for transactional email?
  If we fail open (send anyway), a Redis outage causes an unthrottled burst
  that can get our sending domain blacklisted by the email provider (Sendgrid,
  SES, etc.), which is much harder to recover from than a few delayed emails.
  Delayed emails are annoying. Getting blacklisted breaks all email for all users.

See DESIGN.md §3 for the full argument.
"""

import time
import uuid
import logging
from typing import Tuple

import redis as redis_lib
from django.conf import settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Redis connection — module-level singleton, connection-pooled by redis-py.
# We use a separate DB (db=1) from Celery (db=0) to keep namespaces clean.
# ---------------------------------------------------------------------------
_redis_client = None


def get_redis_client() -> redis_lib.Redis:
    global _redis_client
    if _redis_client is None:
        broker_url = getattr(settings, "CELERY_BROKER_URL", "redis://localhost:6379/0")
        # Use db=1 for rate limiting to separate from Celery broker traffic
        url = broker_url.rsplit("/", 1)[0] + "/1"
        _redis_client = redis_lib.from_url(url, decode_responses=True)
    return _redis_client


# ---------------------------------------------------------------------------
# Lua script for atomic sliding-window check-and-increment.
#
# Arguments (KEYS): [1] = the sorted set key (e.g. "rate_limit:email")
# Arguments (ARGV): [1] = window duration in milliseconds
#                   [2] = max requests per window
#                   [3] = current timestamp in milliseconds
#                   [4] = unique token for this request (UUID)
#
# Returns: [allowed (0|1), current_count, limit]
#   allowed=1 → request is within limit, was recorded
#   allowed=0 → limit exceeded, request NOT recorded
# ---------------------------------------------------------------------------
_SLIDING_WINDOW_LUA = """
local key          = KEYS[1]
local window_ms    = tonumber(ARGV[1])
local limit        = tonumber(ARGV[2])
local now_ms       = tonumber(ARGV[3])
local token        = ARGV[4]

-- Step 1: Remove all entries outside the current window.
-- ZREMRANGEBYSCORE removes members with scores in [-inf, now - window].
-- Score = timestamp_ms, so this removes anything older than window_ms ago.
redis.call('ZREMRANGEBYSCORE', key, '-inf', now_ms - window_ms)

-- Step 2: Count how many requests remain in the window.
local count = redis.call('ZCARD', key)

-- Step 3: If under limit, record this request and allow it.
if count < limit then
    redis.call('ZADD', key, now_ms, token)
    -- Step 4: Set TTL to window + buffer so the key doesn't leak.
    -- Without EXPIRE, old keys for quiet identifiers stay forever.
    redis.call('PEXPIRE', key, window_ms + 1000)
    return {1, count + 1, limit}
else
    -- Over limit: don't record, just return current state.
    redis.call('PEXPIRE', key, window_ms + 1000)
    return {0, count, limit}
end
"""

_script = None


def _get_script():
    """Lazily register the Lua script with Redis. Registration caches the
    SHA on the Redis server so subsequent calls use EVALSHA (faster)."""
    global _script
    if _script is None:
        _script = get_redis_client().register_script(_SLIDING_WINDOW_LUA)
    return _script


def check_rate_limit(
    identifier: str,
    limit: int = 200,
    window_seconds: int = 60,
) -> Tuple[bool, int, int]:
    """
    Check and record a rate-limited action using a sliding window.

    Args:
        identifier:     Scope key, e.g. "email" or "user:42".
        limit:          Max requests allowed in window_seconds.
        window_seconds: Size of the sliding window.

    Returns:
        (allowed, current_count, limit)
        allowed=True  → request is within limit, was recorded.
        allowed=False → limit exceeded, request was NOT recorded.

    Raises:
        Logs a warning and returns (False, 0, limit) if Redis is unavailable
        so the caller treats unavailability as rate-limited (fail closed).
    """
    key = f"rate_limit:{identifier}"
    window_ms = window_seconds * 1000
    now_ms = int(time.time() * 1000)
    token = str(uuid.uuid4())

    try:
        script = _get_script()
        result = script(keys=[key], args=[window_ms, limit, now_ms, token])
        allowed = bool(result[0])
        current = int(result[1])
        cap = int(result[2])
        return allowed, current, cap

    except redis_lib.RedisError as exc:
        # FAIL CLOSED: Redis unavailable → treat as rate limited.
        # See module docstring for rationale.
        logger.warning(
            "Redis unavailable for rate limiting (key=%s): %s. Failing closed.",
            key, exc,
        )
        return False, 0, limit
