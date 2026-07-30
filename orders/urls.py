from django.urls import path
from .views import OrderSummaryView

urlpatterns = [
    # GET /api/orders/summary/
    path("summary/", OrderSummaryView.as_view(), name="order-summary"),
]
