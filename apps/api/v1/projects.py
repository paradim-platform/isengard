"""Project endpoints: list and detail, each project with the albums of it the caller sees, and the creation of an album."""

from django.db.models import Prefetch, QuerySet
from django.http import Http404
from ninja import Router
from ninja.errors import HttpError
from ninja.pagination import LimitOffsetPagination, paginate

from apps.albums.models.project import Project
from apps.albums.services.access import get_project_for, visible_albums, visible_projects
from apps.albums.services.album_creation import AlbumRefused, create_album
from apps.api.auth import SCOPE_ALBUMS_WRITE, required_token, token_user
from apps.api.v1.albums import album_out, visible_parent_album_id
from apps.api.v1.schemas import AlbumIn, AlbumOut, ErrorOut, ProjectOut

router = Router(tags=['Projects'])


def _visible_albums_of_projects(request) -> QuerySet:
    # A project can be visible without all of its albums being visible: only those the caller sees are listed.
    user = token_user(request)
    return visible_albums(user).annotate(parent_album_id=visible_parent_album_id(user)).order_by('name')


@router.get(
    '/',
    response={200: list[ProjectOut]},
    summary='List visible projects',
)
@paginate(LimitOffsetPagination)
async def list_projects(request):
    """Return the projects visible to the caller, ordered by name, each with the albums of it the caller sees.

    The list is paginated with ``limit`` and ``offset``; ``count`` is the total number of visible projects.
    """
    albums = Prefetch('albums', queryset=_visible_albums_of_projects(request), to_attr='visible_albums')
    return visible_projects(token_user(request)).prefetch_related(albums).order_by('name')


@router.get(
    '/{project_id}/',
    response={200: ProjectOut, 404: ErrorOut},
    summary='Project detail',
)
async def get_project(request, project_id: int):
    """Return a single project, provided it is visible to the caller, with the albums of it the caller sees."""
    try:
        project: Project = await get_project_for(token_user(request), project_id)
    except Http404:
        return 404, ErrorOut(detail='Project not found')
    project.visible_albums = [album async for album in _visible_albums_of_projects(request).filter(project=project)]
    return project


@router.post(
    '/{project_id}/albums/',
    response={201: AlbumOut, 401: ErrorOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut, 422: ErrorOut},
    summary='Create an album',
)
async def create_project_album(request, project_id: int, payload: AlbumIn):
    """Create a root album in the project, as the project page's "New album" button.

    Requires a token (an access token: with the ``albums:write`` scope) and to administer the project: one of its stewards,
    or a superuser. The caller becomes the steward of the album (a superuser who is not a steward of the project creates it
    without steward). A name already used by a root album of the project answers 409. To create a sub-album, see
    ``POST /albums/{album_id}/sub-albums/``.
    """
    required_token(request, SCOPE_ALBUMS_WRITE)
    user = token_user(request)
    project = await get_project_for(user, project_id, admin=True)
    try:
        album = await create_album(user, project, **payload.model_dump(mode='json'))
    except AlbumRefused as refused:
        raise HttpError(409 if refused.conflict else 422, refused.message) from refused
    return 201, await album_out(request, pk=album.pk)
