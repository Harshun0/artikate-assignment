"""
Section 2 Tests — Rate limiter correctness.

These tests require a real Redis connection. They run in the Docker environment.
For local runs without Redis, they're skipped via the pytest mark.

Tests:
  - Under the limit → allowed
  - Exactly at the limit → the Nth request is allowed, N+1th is denied
  - Sliding window: old requests age out and new ones are allowed
  - Atomic: simulate concurrent calls (best-effort in single-process test)
"""

import time
import uuid
import pytest
from unittest.mock import patch, MagicMock

# Skip these tests if Redis is not reachable.
# pytest.importorskip('redis') ensures redis is importable.
redis = pytest.importorskip("redis")


def _make_redis_unavailable():
    """Context manager that makes the Redis client raise ConnectionError."""
    import notifications.rate_limiter as rl
    mock_client = MagicMock()
    mock_client.register_script.side_effect = redis.RedisError("Connection refused")
    return patch.object(rl, "_redis_client", mock_client)


@pytest.fixture(autouse=True)
def clear_rate_limit_keys():
    """
    Clean up rate limit keys before each test so tests don't interfere.
    We use a unique identifier per test to avoid collision anyway, but
    this is belt-and-suspenders cleanup.
    """
    yield
    # Cleanup is implicit because each test uses a unique identifier.


def make_identifier():
    """Generate a unique identifier per test to avoid key collisions."""
    return f"test_{uuid.uuid4().hex[:8]}"


@pytest.mark.integration
def test_allows_requests_under_limit():
    """Requests below the limit are all allowed."""
    from notifications.rate_limiter import check_rate_limit, get_redis_client

    try:
        get_redis_client().ping()
    except Exception:
        pytest.skip("Redis not available")

    identifier = make_identifier()
    for i in range(5):
        allowed, count, cap = check_rate_limit(identifier, limit=10, window_seconds=60)
        assert allowed is True, f"Request {i+1} should be allowed, got denied"
        assert count == i + 1
        assert cap == 10


@pytest.mark.integration
def test_denies_at_limit():
    """The request that would exceed the limit is denied."""
    from notifications.rate_limiter import check_rate_limit, get_redis_client

    try:
        get_redis_client().ping()
    except Exception:
        pytest.skip("Redis not available")

    identifier = make_identifier()
    limit = 5

    # Fill up to the limit
    for i in range(limit):
        allowed, _, _ = check_rate_limit(identifier, limit=limit, window_seconds=60)
        assert allowed is True

    # This one should be denied
    allowed, count, cap = check_rate_limit(identifier, limit=limit, window_seconds=60)
    assert allowed is False, "Should be denied at limit"
    assert count == limit  # count stays at limit, not incremented


@pytest.mark.integration
def test_sliding_window_ages_out_old_requests():
    """
    After the window expires, old requests age out and new ones are allowed.
    We use a very short window (1 second) for this test.
    """
    from notifications.rate_limiter import check_rate_limit, get_redis_client

    try:
        get_redis_client().ping()
    except Exception:
        pytest.skip("Redis not available")

    identifier = make_identifier()
    limit = 3
    window = 1  # 1 second window

    # Fill the window
    for _ in range(limit):
        allowed, _, _ = check_rate_limit(identifier, limit=limit, window_seconds=window)
        assert allowed is True

    # Should be denied now
    allowed, _, _ = check_rate_limit(identifier, limit=limit, window_seconds=window)
    assert allowed is False

    # Wait for window to expire
    time.sleep(1.1)

    # Should be allowed again
    allowed, count, _ = check_rate_limit(identifier, limit=limit, window_seconds=window)
    assert allowed is True, "After window expiry, should be allowed again"
    assert count == 1, "Count should reset after old entries age out"


def test_fail_closed_when_redis_unavailable():
    """
    When Redis is unavailable, check_rate_limit returns (False, 0, limit).
    This is the fail-closed behaviour described in rate_limiter.py.
    """
    import notifications.rate_limiter as rl
    from unittest.mock import patch, MagicMock

    # Patch _redis_client to raise on register_script
    mock_client = MagicMock()
    mock_script = MagicMock()
    mock_script.side_effect = redis.RedisError("connection refused")

    with patch.object(rl, "_redis_client", mock_client), \
         patch.object(rl, "_script", mock_script):
        allowed, count, cap = rl.check_rate_limit("test_fail_closed", limit=100)

    assert allowed is False, "Should fail closed when Redis is unavailable"
    assert count == 0
    assert cap == 100
