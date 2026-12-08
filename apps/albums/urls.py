from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import path

from apps.albums.views.albums.edit import edit_album

from .views.albums.copy import copy_data_to_album
from .views.albums.create import create_album, create_sub_album, create_token
from .views.albums.delete import delete_album
from .views.albums.download import download_series
from .views.albums.duplicate import duplicate_album_view
from .views.albums.export import export_album_csv, export_album_xlsx
from .views.albums.favorite import favorite_album
from .views.albums.freeze import freeze_album_view
from .views.albums.list import album_patient_studies, album_study_selection_view, get_copy_destination_albums, list_album_studies, list_project_albums
from .views.albums.members import manage_album_members
from .views.albums.remove import remove_series_from_album
from .views.albums.storage import album_storage_view
from .views.albums.tokens import tokens
from .views.albums.upload import cancel_upload, upload_dicom, upload_finish, upload_progress
from .views.profile.dicomweb_tokens import profile_dicomweb_tokens, revoke_profile_dicomweb_token
from .views.profile.tokens import create_profile_token, profile_tokens, revoke_profile_token
from .views.projects.create import create_project
from .views.projects.delete import delete_project
from .views.projects.edit import edit_project
from .views.projects.list import list_projects
from .views.projects.members import manage_project_members
from .views.search.studies import search_studies_view
from .views.series.list import list_study_series
from .views.series.tags import instance_tags, series_tag_instances, series_tags, study_tags
from .views.series.viewer import open_patient_viewer, open_viewer


def redirect_to_albums_list(_: HttpRequest) -> HttpResponse:
    return redirect('list_projects')


urlpatterns = [
    path('', redirect_to_albums_list, name='index'),
    path('projects/', list_projects, name='list_projects'),
    path('projects/<int:project_id>/delete/', delete_project, name='delete_project'),
    path('projects/create/', create_project, name='create_project'),
    path('projects/<int:project_id>/edit/', edit_project, name='edit_project'),
    path('projects/<int:project_id>/', list_project_albums, name='list_project_albums'),
    path('albums/<str:album_id>/delete/', delete_album, name='delete_album'),
    path('albums/<str:album_id>/upload-dicom/', upload_dicom, name='upload_dicom'),
    path('albums/<str:album_id>/upload-dicom/cancel/', cancel_upload, name='cancel_upload'),
    path('albums/<str:album_id>/uploads/<str:upload_id>/progress/', upload_progress, name='upload_progress'),
    path('albums/<str:album_id>/uploads/<str:upload_id>/finish/', upload_finish, name='upload_finish'),
    path('albums/create/', create_album, name='create_album'),
    path('albums/<str:album_id>/edit/', edit_album, name='edit_album'),
    path('albums/<str:album_id>/sub-albums/create/', create_sub_album, name='create_sub_album'),
    path('albums/<str:album_id>/freeze/', freeze_album_view, name='freeze_album'),
    path('albums/<str:album_id>/duplicate/', duplicate_album_view, name='duplicate_album'),
    path('albums/<str:album_id>/studies/<str:study_id>/', list_study_series, name='study_series'),
    path('albums/<str:album_id>/tokens/', tokens, name='album_tokens'),
    path('albums/<str:album_id>/tokens/create-token/', create_token, name='create_token'),
    path('albums/<str:album_id>/tokens/<int:token_id>/revoke/', tokens, name='revoke_token'),
    path('albums/<str:album_id>/', list_album_studies, name='album_studies'),
    path('albums/<str:album_id>/selection/', album_study_selection_view, name='album_study_selection'),
    path('albums/<str:album_id>/patient-studies/', album_patient_studies, name='album_patient_studies'),
    path('albums/<str:album_id>/download-series/', download_series, name='download_series'),
    path('albums/<str:album_id>/export.csv', export_album_csv, name='export_album_csv'),
    path('albums/<str:album_id>/export.xlsx', export_album_xlsx, name='export_album_xlsx'),
    path('projects/<int:project_id>/albums/<str:album_id>/', get_copy_destination_albums, name='get_copy_destination_albums'),
    path('albums/<str:album_id>/copy/', copy_data_to_album, name='copy_data_to_album'),
    path('albums/<str:album_id>/favorite/', favorite_album, name='favorite_album'),
    path('albums/<str:album_id>/storage/', album_storage_view, name='album_storage'),
    path('albums/<str:album_id>/members/', manage_album_members, name='manage_album_members'),
    path('search/', search_studies_view, name='search_studies'),
    path('profile/tokens/', profile_tokens, name='profile_tokens'),
    path('profile/tokens/create-token/', create_profile_token, name='create_profile_token'),
    path('profile/tokens/<int:token_id>/revoke/', revoke_profile_token, name='revoke_profile_token'),
    path('profile/dicomweb-tokens/', profile_dicomweb_tokens, name='profile_dicomweb_tokens'),
    path('profile/dicomweb-tokens/<int:token_id>/revoke/', revoke_profile_dicomweb_token, name='revoke_profile_dicomweb_token'),
    path('projects/<int:project_id>/members/', manage_project_members, name='manage_project_members'),
    path('albums/<str:album_id>/remove_series_of_album/', remove_series_from_album, name='remove_series_from_album'),
    path('albums/<str:album_id>/studies/<str:study_id>/viewer/', open_viewer, name='open_viewer'),
    path('albums/<str:album_id>/patient-viewer/', open_patient_viewer, name='open_patient_viewer'),
    path('albums/<str:album_id>/studies/<str:study_id>/tags/', study_tags, name='study_tags'),
    path('albums/<str:album_id>/series/<str:series_id>/tags/', series_tags, name='series_tags'),
    path('albums/<str:album_id>/series/<str:series_id>/instances/', series_tag_instances, name='series_tag_instances'),
    path('albums/<str:album_id>/series/<str:series_id>/tags/<str:instance_id>/', instance_tags, name='instance_tags'),
]
