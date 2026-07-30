"""
Section 3 — TenantMiddleware.

Extracts the tenant from the incoming request and sets it in the ContextVar
for the duration of the request. Resets the context after the response.

============================================================
  TWO STRATEGIES: SUBDOMAIN vs JWT HEADER
============================================================

Strategy 1 — Subdomain (e.g. acme.artikate.io):
  - Extract host header: request.META.get('HTTP_HOST')
  - Split on '.' and take the first component as the subdomain slug.
  - Look up Tenant.objects.get(subdomain=slug).
  
  PROS: Works without auth header wiring; tenant is visible in browser URL bar;
        natural separation per client (different SSL cert, different DNS).
  CONS: Requires wildcard DNS and SSL certs; breaks in local dev without custom
        host entries; doesn't work for mobile apps that call a fixed domain.

Strategy 2 — JWT Header (e.g. Authorization: Bearer <token>):
  - Extract the Bearer token from the Authorization header.
  - Decode it to read the 'tenant_id' claim.
  - Look up Tenant.objects.get(pk=tenant_id).

  PROS: Works for any client (mobile, CLI, B2B API); no DNS setup needed;
        tenant can be switched per-request (multi-tenant admin tools).
  CONS: Every request requires JWT decode overhead; tenant identity is opaque
        to caches/CDNs; JWT expiry adds complexity (refresh tokens, etc.).

WHICH TO USE IN PROD:
  For a SaaS web product with branded subdomains: subdomain approach.
  For a B2B API product with mobile/CLI clients: JWT header approach.
  For maximum compatibility (like this assessment): support both, prefer
  subdomain if present, fall back to JWT.

This middleware does exactly that. Subdomain takes priority; if no subdomain
is matched, it tries the JWT header. If neither resolves a tenant and the path
is not public (non-API paths like /admin/, /silk/), it returns a 400 response.

============================================================
  WHY try/finally FOR CONTEXT RESET?
============================================================

Without finally:
    token = set_tenant(tenant)
    response = get_response(request)  # if this raises, reset() never runs
    reset_tenant(token)               # never reached on exception

With finally:
    token = set_tenant(tenant)
    try:
        response = get_response(request)
    finally:
        reset_tenant(token)           # ALWAYS runs, even if view raises 500

If the context isn't reset, the same thread/coroutine handling the next request
inherits the previous request's tenant. In gunicorn sync workers, this means
Request A's tenant leaks into Request B silently. That's catastrophic.
"""

import logging

import jwt
from django.conf import settings
from django.http import JsonResponse

from .context import set_tenant, reset_tenant

logger = logging.getLogger(__name__)

# Paths that don't require a tenant context.
# WHY a tuple rather than checking URL names? Middleware runs before URL routing,
# so we can only inspect the raw path. This is the standard Django middleware pattern.
PUBLIC_PATHS = ("/admin/", "/silk/", "/static/", "/favicon.ico")


class TenantMiddleware:
    """
    WSGI-compatible middleware (also works with ASGI since Django 3.1+
    wraps sync middleware in async-to-sync adapters automatically).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Skip tenant resolution for paths that don't need it.
        if any(request.path.startswith(p) for p in PUBLIC_PATHS):
            return self.get_response(request)

        tenant = self._resolve_tenant(request)

        if tenant is None:
            return JsonResponse(
                {"error": "Tenant could not be resolved from subdomain or JWT."},
                status=400,
            )

        if not tenant.is_active:
            return JsonResponse(
                {"error": f"Tenant '{tenant.subdomain}' is suspended."},
                status=403,
            )

        # Set the tenant context for this request.
        token = set_tenant(tenant)
        try:
            response = self.get_response(request)
        finally:
            # ALWAYS reset — see module docstring for why.
            reset_tenant(token)

        return response

    def _resolve_tenant(self, request):
        """Try subdomain first, then JWT Bearer header."""
        tenant = self._tenant_from_subdomain(request)
        if tenant:
            return tenant
        return self._tenant_from_jwt(request)

    def _tenant_from_subdomain(self, request):
        """
        Extract subdomain from Host header.
        e.g. 'acme.artikate.io' → subdomain='acme'
        Returns None if the host has no subdomain or subdomain doesn't match a Tenant.
        """
        from .models import Tenant

        host = request.META.get("HTTP_HOST", "")
        # Strip port if present (e.g. localhost:8000)
        host = host.split(":")[0]
        parts = host.split(".")

        # A valid subdomain host has ≥3 parts: sub.domain.tld
        # 'localhost' or '127.0.0.1' won't match (they're not multi-part).
        if len(parts) < 3:
            return None

        subdomain = parts[0]
        try:
            return Tenant.objects.get(subdomain=subdomain, is_active=True)
        except Tenant.DoesNotExist:
            return None

    def _tenant_from_jwt(self, request):
        """
        Extract tenant_id from a JWT Bearer token in the Authorization header.
        Token must contain claim: {"tenant_id": <int>}
        """
        from .models import Tenant

        auth_header = request.META.get("HTTP_AUTHORIZATION", "")
        if not auth_header.startswith("Bearer "):
            return None

        token_str = auth_header[len("Bearer "):]
        try:
            payload = jwt.decode(
                token_str,
                settings.JWT_SECRET,
                algorithms=["HS256"],
            )
            tenant_id = payload.get("tenant_id")
            if not tenant_id:
                return None
            return Tenant.objects.get(pk=tenant_id, is_active=True)
        except jwt.ExpiredSignatureError:
            logger.warning("Expired JWT presented for tenant resolution.")
            return None
        except jwt.InvalidTokenError as exc:
            logger.warning("Invalid JWT for tenant resolution: %s", exc)
            return None
        except Tenant.DoesNotExist:
            return None
