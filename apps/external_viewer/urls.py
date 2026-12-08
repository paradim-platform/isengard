from django.urls import path

from apps.external_viewer.views import launch_viewer

# Session-authenticated, like the album pages: config/urls.py mounts the public endpoints (configuration, DICOMweb) apart.
urlpatterns = [
    path('albums/<str:album_id>/external-viewer/', launch_viewer, name='launch_external_viewer'),
]
