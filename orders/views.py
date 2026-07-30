"""
Section 1 — /api/orders/summary/ endpoint.

The view exposes both the buggy and fixed serializer via a query param
so you can hit the endpoint, look at django-silk, and see the query count
difference directly.

Usage:
    GET /api/orders/summary/          → fixed version (3 queries)
    GET /api/orders/summary/?version=buggy  → buggy version (~1000+ queries)

django-silk captures every request. After hitting both, open /silk/ and
compare query counts side-by-side. The evidence screenshot is in
docs/silk_before_after.txt.
"""

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from .models import Order
from .serializers import OrderSummaryBuggySerializer, OrderSummaryFixedSerializer


class OrderSummaryView(APIView):
    """
    Returns all orders with customer name, total, and line items.

    Querystring:
        version=buggy   use the un-optimised serializer (for demonstration)
        version=fixed   (default) use the optimised serializer
    """

    def get(self, request):
        version = request.query_params.get("version", "fixed")

        if version == "buggy":
            # BUGGY path: plain queryset, no prefetch/select_related.
            # Every access to order.customer and order.items.all() inside the
            # serializer will issue a new DB query.
            queryset = Order.objects.all()
            serializer = OrderSummaryBuggySerializer(queryset, many=True)
        else:
            # FIXED path: one select_related + one prefetch chain.
            # select_related('customer')  → JOIN orders ON customers, 0 extra queries per order
            # prefetch_related('items')   → IN query for all items, 0 extra per order
            # prefetch_related('items__product') → IN query for all products, 0 extra per item
            queryset = (
                Order.objects
                .select_related("customer")
                .prefetch_related("items__product")
                .order_by("-created_at")
            )
            serializer = OrderSummaryFixedSerializer(queryset, many=True)

        return Response(serializer.data, status=status.HTTP_200_OK)
