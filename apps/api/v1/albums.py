"""Album endpoints: list, detail and its change, studies, series, the creation of a sub-album, the copy of series to another album,
and the duplication of an album."""

from datetime import date
from enum import Enum

from django.conf import settings
from django.db.models import Exists, F, OuterRef, QuerySet, Subquery
from django.utils import translation
from ninja import Query, Router
from ninja.errors import HttpError
from ninja.pagination import LimitOffsetPagination, paginate

from apps.albums.models.album import Album
from apps.albums.models.album_membership import AlbumMembership
from apps.albums.services.access import PERMISSIONS, albums_where, get_album_for, series_scope, visible_albums
from apps.albums.services.album_counts import attach_counts
from apps.albums.services.album_creation import AlbumRefused, create_sub_album
from apps.albums.services.album_duplication import DuplicationRefused, Mode, duplicate_album
from apps.albums.services.album_editing import update_album
from apps.albums.services.series_copy import CopyRefused, copy_series
from apps.albums.services.study_filters import StudyFilters, album_study_slice
from apps.api.auth import SCOPE_ALBUMS_WRITE, required_token, token_user
from apps.api.v1.schemas import (
    AlbumDuplicateIn,
    AlbumDuplicateOut,
    AlbumOut,
    AlbumPatchIn,
    AlbumStudyPageOut,
    ErrorOut,
    SeriesCopyIn,
    SeriesCopyOut,
    SeriesOut,
    SubAlbumIn,
)
from apps.core.models.study import Study

router = Router(tags=['Albums'])

# The permissions the album list filters on: ``is_admin`` and the grantable ``can_*`` ones.
Permission = Enum('Permission', {permission: permission for permission in PERMISSIONS}, type=str)


def visible_parent_album_id(user) -> Subquery:
    """Annotation: the ``album_id`` of the album's parent when ``user`` sees it, else None, so that a hidden album is not revealed."""
    return Subquery(visible_albums(user).filter(pk=OuterRef('parent_id')).values('album_id')[:1])


def _albums_out(request) -> QuerySet[Album]:
    """The albums visible to the caller, with the fields of ``AlbumOut`` that are not columns of the album, but the counts:
    those are set on the albums of the page only, by ``CountedLimitOffsetPagination`` or ``album_out``."""
    user = token_user(request)
    return visible_albums(user).annotate(project_name=F('project__name'), parent_album_id=visible_parent_album_id(user)).prefetch_related('keywords')


async def album_out(request, **lookup) -> Album:
    """The visible album matching ``lookup``, with every field of ``AlbumOut``. Raises Album.DoesNotExist."""
    return (await attach_counts([await _albums_out(request).aget(**lookup)]))[0]


class CountedLimitOffsetPagination(LimitOffsetPagination):
    """``LimitOffsetPagination`` that sets the counts of ``AlbumOut`` on the albums of the page, in one grouped query
    (``album_counts``): counting in the query of the list would count every visible album, not the page only.

    The counts cover the album's own series, not those a sub-album inherits from its parent albums.
    """

    async def apaginate_queryset(self, queryset, pagination, request, **params):
        page = await super().apaginate_queryset(queryset, pagination, request, **params)
        await attach_counts(page[self.items_attribute])
        return page


@router.get(
    '/',
    response={200: list[AlbumOut]},
    summary='List visible albums',
)
@paginate(CountedLimitOffsetPagination)
async def list_albums(request, project: int | None = None, permission: Query[list[Permission]] = None, keyword: str | None = None):
    """Return the albums visible to the caller, ordered by name.

    ``project`` narrows the list to the albums of that project. ``permission``, repeatable, narrows it to the albums
    where the caller holds every permission given (e.g. ``?permission=can_upload&permission=can_create_token``).
    ``keyword`` narrows it to the albums with that keyword, whatever its case.
    The list is paginated with ``limit`` and ``offset``; ``count`` is the total number of visible albums.
    """
    albums = _albums_out(request)
    if project is not None:
        albums = albums.filter(project_id=project)
    if keyword:
        albums = albums.filter(keywords__name__iexact=keyword.strip())
    for required in permission or []:
        albums = albums.filter(pk__in=albums_where(token_user(request), required.value).values('pk'))
    return albums.order_by('name')


@router.get(
    '/{album_id}/',
    response={200: AlbumOut, 404: ErrorOut},
    summary='Album detail',
)
async def get_album(request, album_id: str):
    """Return the detail of a single album, provided it is visible to the caller."""
    try:
        return await album_out(request, album_id=album_id)
    except Album.DoesNotExist:
        return 404, ErrorOut(detail='Album not found')


@router.get(
    '/{album_id}/studies/',
    response={200: AlbumStudyPageOut, 404: ErrorOut},
    summary='List studies of an album',
)
async def list_album_studies(
    request,
    album_id: str,
    patient_id: str = '',
    patient_name: str = '',
    date_from: date | None = None,
    date_to: date | None = None,
    description: str = '',
    modality: Query[list[str]] = None,
    own: bool = False,
    limit: int = Query(settings.NINJA_PAGINATION_PER_PAGE, ge=1, le=settings.NINJA_PAGINATION_MAX_LIMIT),
    offset: int = Query(0, ge=0),
):
    """Return the studies the album shows, with the filters of its page, ordered by patient ID, latest first.

    ``patient_id`` and ``description`` match a part of the field; every word of ``patient_name`` must appear (``john doe``
    matches ``DOE^JOHN``); ``date_from`` and ``date_to`` bound the study date; ``modality``, repeatable, keeps the studies
    with a series of one of these modalities; ``own`` keeps a sub-album's own series, without those of its parent albums.
    Each study gives the modalities and the number of its series the album shows. The album must be visible to the caller.
    The list is paginated with ``limit`` and ``offset``; ``count`` is the number of matching studies.
    """
    user = token_user(request)
    try:
        album = await visible_albums(user).aget(album_id=album_id)
    except Album.DoesNotExist:
        return 404, ErrorOut(detail='Album not found')
    filters = StudyFilters(
        patient_id=patient_id.strip(),
        patient_name=patient_name.strip(),
        date_from=date_from,
        date_to=date_to,
        description=description.strip(),
        modalities=tuple(sorted({value.strip() for value in modality or [] if value.strip()})),
        own_only=own,
    )
    scope = await series_scope(user, album, inherited=not own)
    studies, count = await album_study_slice(scope, filters, offset, limit)
    return AlbumStudyPageOut(items=studies, count=count)


@router.get(
    '/{album_id}/series/',
    response={200: list[SeriesOut], 404: ErrorOut},
    summary='List series of an album',
)
@paginate(LimitOffsetPagination)
async def list_album_series(request, album_id: str, modality: str | None = None):
    """Return the series the album shows, ordered by UID: its own and, for a sub-album, those of its parent albums the caller sees.

    ``modality`` narrows the list to the series of that modality (e.g. ``CT``).
    ``inherited`` is true for a series shown from a parent album, that the album does not hold itself.
    The album must be visible to the caller (public or the user is a member/steward).
    The list is paginated with ``limit`` and ``offset``; ``count`` is the total number of series the album shows.
    """
    user = token_user(request)
    try:
        album = await visible_albums(user).aget(album_id=album_id)
    except Album.DoesNotExist as exc:
        # Raised rather than returned: a returned (status, body) tuple would be paginated as a list.
        raise HttpError(404, 'Album not found') from exc
    scope = await series_scope(user, album)
    if modality is not None:
        scope = scope.filter(modality=modality)
    return _series_out(album, scope).order_by('uid')


def _series_out(album: Album, scope: QuerySet) -> QuerySet:
    """``scope`` with the fields of ``SeriesOut`` that are not columns of the series."""
    held_by_album = Album.series.through.objects.filter(album=album, series=OuterRef('pk'))
    return scope.annotate(inherited=~Exists(held_by_album), study_uid=F('study__uid'), study_date=F('study__date'))


@router.get(
    '/{album_id}/studies/{study_uid}/series/',
    response={200: list[SeriesOut], 404: ErrorOut},
    summary='List series of a study of an album',
)
async def list_album_study_series(request, album_id: str, study_uid: str, own: bool = False):
    """Return the series of the study (by its StudyInstanceUID) that the album shows, ordered by modality, description and UID.

    ``own`` keeps a sub-album's own series, without those of its parent albums, as the album page's filter. ``inherited``
    is true for a series shown from a parent album. The album must be visible to the caller, and show at least one series
    of the study: else 404.
    """
    user = token_user(request)
    try:
        album = await visible_albums(user).aget(album_id=album_id)
    except Album.DoesNotExist:
        return 404, ErrorOut(detail='Album not found')
    # The study is looked up among those the album shows, its parents' included: with ``own``, a study the album only
    # inherits answers an empty list.
    scope = await series_scope(user, album)
    try:
        study = await Study.objects.filter(pk__in=scope.values('study_id')).aget(uid=study_uid)
    except Study.DoesNotExist:
        return 404, ErrorOut(detail='Study not found in this album')
    if own:
        scope = await series_scope(user, album, inherited=False)
    return [s async for s in _series_out(album, scope.filter(study=study)).order_by('modality', 'description', 'uid')]


@router.post(
    '/{album_id}/sub-albums/',
    response={201: AlbumOut, 401: ErrorOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut, 422: ErrorOut},
    summary='Create a sub-album',
)
async def create_album_sub_album(request, album_id: str, payload: SubAlbumIn):
    """Create a sub-album of the album, in its project, e.g. to receive the results of an algorithm run on the album's series.

    Requires a token (an access token: with the ``albums:write`` scope) and ``can_create_subalbum`` on the album, as the album page's "New sub-album" button. The
    caller becomes the steward of the sub-album, which shows the series of its parent albums next to its own. A name
    already used by a sub-album of the same album answers 409: list the albums of the project to reuse it (sub-albums of
    other albums may share the name). Then create a token of the
    sub-album (``POST /albums/{album_id}/tokens/``) to store the results through DICOMweb STOW-RS.
    """
    required_token(request, SCOPE_ALBUMS_WRITE)
    user = token_user(request)
    parent = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_CREATE_SUBALBUM)
    try:
        album = await create_sub_album(user, parent, name=payload.name, description=payload.description, category=payload.category.value)
    except AlbumRefused as refused:
        raise HttpError(409 if refused.conflict else 422, refused.message) from refused
    return 201, await album_out(request, pk=album.pk)


@router.post(
    '/{album_id}/copy/',
    response={200: SeriesCopyOut, 401: ErrorOut, 403: ErrorOut, 404: ErrorOut, 422: ErrorOut},
    summary='Copy series to another album of the project',
)
async def copy_album_series(request, album_id: str, payload: SeriesCopyIn):
    """Copy series the album shows into ``destination``, another album of the same project, as the album page's "Copy" button.

    ``series`` lists their SeriesInstanceUIDs (``GET /albums/{album_id}/series/``), 1000 at most per call. Requires a token (an
    access token: with the ``albums:write`` scope), ``can_copy_data`` on the album and ``can_upload`` on the destination, which
    a frozen album or a folder never grants: ``GET /albums/?project={project_id}&permission=can_upload`` lists the possible destinations.
    A series the album does not show answers 404, and nothing is copied. A series the album inherits from a parent album
    also requires ``can_copy_data`` on a parent album holding it: without it, it is left out (``not_permitted``). A series a
    parent album of the destination holds is already shown by the destination, and is not copied (``already_shown``).
    Copying again is harmless: what the destination holds is listed in ``already_held``.

    The copy links the series to the destination in Isengard: nothing is copied in Orthanc, nor removed from the album.
    """
    required_token(request, SCOPE_ALBUMS_WRITE)
    user = token_user(request)
    source = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_COPY_DATA)
    destination = await get_album_for(user, payload.destination, AlbumMembership.Permissions.CAN_UPLOAD)
    uids = {uid.strip() for uid in payload.series if uid.strip()}
    if not uids:
        return 422, ErrorOut(detail='No series to copy.')
    try:
        result = await copy_series(user, source, destination, uids)
    except CopyRefused as refused:
        return 422, ErrorOut(detail=refused.message)
    return SeriesCopyOut(
        source=source.album_id,
        destination=destination.album_id,
        copied=[s.uid for s in result.copied],
        already_held=[s.uid for s in result.already_held],
        already_shown=[s.uid for s in result.already_shown],
        not_permitted=[s.uid for s in result.not_permitted],
    )


@router.post(
    '/{album_id}/duplicate/',
    response={201: AlbumDuplicateOut, 401: ErrorOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut, 422: ErrorOut},
    summary='Duplicate an album into a new album of its project',
)
async def duplicate_album_endpoint(request, album_id: str, payload: AlbumDuplicateIn):
    """Duplicate the album into a new album of its project, as the album page's "Duplicate" button.

    Requires a token (an access token: with the ``albums:write`` scope) and to administer the project: one of its stewards,
    or a superuser; anyone else who sees the album gets 403. ``mode`` says what the copy holds:
    ``album`` (the default) its own series (all of a root album; a sub-album's own data, without what it inherits);
    ``merged`` a sub-album's series and those it inherits from its parent albums, in one root album;
    ``lineage`` the same tree: a copy of each parent album, root first, then the copy of the sub-album under them, each
    holding the series of its original. ``merged`` and ``lineage`` on a root album answer 422.

    Each copy takes the description, keywords, licence, reference, contact and category of its original; ``category``
    changes the copy's, and is required for a frozen album, whose copy is a live album. A copy holds series: ``folder`` answers
    422, and so does duplicating a folder, which holds none (its sub-albums are not copied). The rights are never copied: no
    member, steward or token; every copy is private and the caller becomes its steward (a superuser who is not a member
    of the project creates it without steward). ``parent_names`` names the copies of the parent albums (by their
    ``album_id``); the others are named "<name> (copy)". A root copy named like a root album of the project answers 409, and
    nothing is created. The copies link the album's series in Isengard: nothing is copied in Orthanc.
    """
    required_token(request, SCOPE_ALBUMS_WRITE)
    user = token_user(request)
    album = await get_album_for(user, album_id)
    try:
        # The default names of the parents' copies in English, whatever the Accept-Language of the call, as the messages.
        with translation.override('en'):
            duplicate = await duplicate_album(
                user,
                album,
                name=payload.name,
                mode=Mode(payload.mode.value),
                category=payload.category.value if payload.category else None,
                parent_names=payload.parent_names,
            )
    except DuplicationRefused as refused:
        raise HttpError(409 if refused.conflict else 422, refused.message) from refused
    return 201, AlbumDuplicateOut(
        album=await album_out(request, pk=duplicate.album.pk),
        parents=[await album_out(request, pk=parent.pk) for parent in duplicate.parents],
        series_count=duplicate.series_count,
    )


@router.patch(
    '/{album_id}/',
    response={200: AlbumOut, 401: ErrorOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut, 422: ErrorOut},
    summary='Change the details of an album',
)
async def update_album_details(request, album_id: str, payload: AlbumPatchIn):
    """Change the details of the album: those sent, the others kept, as the details form of its settings page.

    Requires a token (an access token: with the ``albums:write`` scope) and ``can_manage_settings`` on the album, as the
    details of its settings page: its administrators (its stewards, the stewards of its project, the superusers) hold it.
    ``keywords`` replaces all the keywords. A name already used by a sibling (another root album of the project, or
    another sub-album of the same album) answers 409. A frozen album keeps the
    Snapshot category and a folder the Folder one, whatever ``category`` says; an existing album never becomes a folder
    (``folder`` answers 422). The stewards and the members are not details: see ``/albums/{album_id}/members/``.
    """
    required_token(request, SCOPE_ALBUMS_WRITE)
    user = token_user(request)
    album = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_MANAGE_SETTINGS)
    changes = payload.model_dump(exclude_unset=True, mode='json')
    if any(value is None for value in changes.values()):
        raise HttpError(422, 'A detail cannot be null: leave it out to keep it.')
    try:
        await update_album(user, album, **changes)
    except AlbumRefused as refused:
        raise HttpError(409 if refused.conflict else 422, refused.message) from refused
    return await album_out(request, pk=album.pk)
