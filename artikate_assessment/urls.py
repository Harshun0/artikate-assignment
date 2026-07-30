"""
URL configuration for artikate_assessment.

URL design:
  /api/orders/   — Section 1 endpoints (DRF)
  /silk/         — django-silk profiler UI (dev only)
  /admin/        — Django admin
"""

from django.contrib import admin
from django.urls import path, include
from django.conf import settings

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/orders/", include("orders.urls")),
]

# Mount silk profiler UI only in DEBUG mode.
# In production you'd gate this behind auth or remove it entirely.
if settings.DEBUG:
    urlpatterns += [path("silk/", include("silk.urls", namespace="silk"))]
