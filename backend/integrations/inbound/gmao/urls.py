from django.urls import path

from .order_views import (
    GMAOEventAckView,
    GMAOEventListView,
    GMAOObservationCreateView,
    GMAOOrderCreateView,
    GMAOOrderStatusView,
)
from .views import GMAOLoginView, GMAOPropertySearchView

urlpatterns = [
    path("auth/login/", GMAOLoginView.as_view(), name="gmao-inbound-login"),
    path(
        "properties/",
        GMAOPropertySearchView.as_view(),
        name="gmao-inbound-properties",
    ),
    path("orders/", GMAOOrderCreateView.as_view(), name="gmao-inbound-order-create"),
    path("orders/status/", GMAOOrderStatusView.as_view(), name="gmao-inbound-order-status"),
    path(
        "orders/observations/",
        GMAOObservationCreateView.as_view(),
        name="gmao-inbound-observation-create",
    ),
    path("events/", GMAOEventListView.as_view(), name="gmao-inbound-events"),
    path("events/ack/", GMAOEventAckView.as_view(), name="gmao-inbound-events-ack"),
]
