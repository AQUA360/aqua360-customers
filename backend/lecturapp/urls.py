from django.urls import path, include
from rest_framework.routers import DefaultRouter

from billing.views.reader_alert_view import ReaderAlertAppViewSet
from notification.views.incident_view import IncidentAppViewSet
from service.views.route_position_view import RoutePositionAppViewSet
from service.views.supply_point_placement_view import SupplyPointPlacementAppViewSet
from . import announcement_views, cluster_views, views, views_v2

# Create a router for ViewSets
router = DefaultRouter()
router.register(r'reader-alerts', ReaderAlertAppViewSet, basename='reader-alert-app')
router.register(r'supply-placements', SupplyPointPlacementAppViewSet, basename='supply-placement-app')
router.register(r'positions', RoutePositionAppViewSet, basename='route-position-app')
router.register(r'incidents', IncidentAppViewSet, basename='incident-app')
# Gestió dels avisos de l'app des del Customers (usuaris del Customers, no operaris)
router.register(r'announcements', announcement_views.AppAnnouncementViewSet, basename='lecturapp-announcement')

urlpatterns = [
    # Authentication endpoints
    path('auth/login/', views.AuthenticationView.as_view(), name='lecturapp-login'),
    path('auth/validate-token/', views.validate_token, name='lecturapp-validate-token'),
    path('auth/password-change/', views.password_change, name='lecturapp-password-change'),
    path('auth/logout/', views.operator_logout, name='lecturapp-logout'),
    path('auth/profile/', views.operator_profile, name='lecturapp-profile'),
    
    # Protected endpoints
    path('reading-batches/', views.reading_batches, name='lecturapp-reading-batches'),
    path('reading-batch/<int:reading_batch_id>/routes/', views.reading_batch_routes, name='lecturapp-reading-batch-routes'),
    path('reading-batch/<int:reading_batch_id>/routes/detailed/', views.reading_batch_routes_detailed, name='lecturapp-reading-batch-routes-detailed'),
    path('reading-batch/routes/detailed/status/<str:task_id>/', views.reading_batch_routes_detailed_status, name='lecturapp-reading-batch-routes-detailed-status'),
    path('sync-readings/<int:reading_batch_id>/', views.sync_readings, name='lecturapp-sync-readings'),
    # Bateries de la finca, sota demanda (no van amb la descàrrega del lot)
    path('properties/<int:property_id>/clusters/', cluster_views.property_clusters, name='lecturapp-property-clusters'),
    path('clusters/<int:cluster_id>/photos/', cluster_views.upload_cluster_photo, name='lecturapp-cluster-photo-upload'),
    path('clusters/<int:cluster_id>/photos/<int:photo_id>/', cluster_views.cluster_photo, name='lecturapp-cluster-photo'),
    # Versió 2 de l'app: per posicions, sense finques (la v1 de dalt no es toca)
    path('v2/reading-batch/<int:reading_batch_id>/routes/', views_v2.reading_batch_routes, name='lecturapp-v2-reading-batch-routes'),
    path('v2/reading-batch/<int:reading_batch_id>/routes/detailed/', views_v2.reading_batch_routes_detailed, name='lecturapp-v2-reading-batch-routes-detailed'),
    path('v2/positions/<int:position_id>/clusters/', views_v2.position_clusters, name='lecturapp-v2-position-clusters'),
    path('v2/positions/<int:position_id>/', views_v2.position_observation, name='lecturapp-v2-position-observation'),
    # Lectures, estat dels comptadors i observacions d'un lot ja assignat (l'app ho demana periòdicament)
    path('v2/reading-batch/<int:reading_batch_id>/updates/', views_v2.reading_batch_updates, name='lecturapp-v2-reading-batch-updates'),
    # Avisos per a l'app (cada un es mostra un sol cop a cada dispositiu)
    path('v2/announcements/', announcement_views.app_announcements, name='lecturapp-v2-announcements'),
    # Include router URLs (all require authentication)
    path('', include(router.urls)),
] 