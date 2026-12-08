"""Who may do what on albums and projects: the single authorization module of the HTML views, the REST API and DICOMweb.

The permission model is documented in ``docs/album-access-docs.md``. In short:
- an album is *visible* to a user as defined by ``AlbumQuerySet.visible_to``; a project as defined by ``ProjectQuerySet.visible_to``;
- the *administrators* of an album (``ADMIN``) are the superusers, its stewards and the stewards of its project;
- an administrator holds every permission; anyone else holds a permission of ``AlbumMembership.GRANTABLE_PERMISSIONS``
  through a membership row of the album, given to them directly or to one of their groups;
- a sub-album extends its parent: it shows its own series and, read-only, those of its ancestors the user can see
  (``series_scope``). Writes only ever touch the album's own series;
- a *frozen* album (``Album.frozen_at``, a snapshot made by freezing an album) never changes, and a *folder* (category
  Folder) holds no series of its own: on both (``Album.series_locked``), ``LOCKED_DENIED``, the permissions that add or
  remove series, are denied to everyone, superusers and administrators included. Their sub-albums are ordinary albums.

Lookups raise Http404 for what the user may not see, so that its existence is not revealed, and PermissionDenied for what
they see but may not do. Identifiers sent by the client are only ever resolved within the scope of the album of the URL.
"""

from collections.abc import Iterable

from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import PermissionDenied
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.http import Http404

from apps.albums.models.album import Album
from apps.albums.models.album_membership import AlbumMembership
from apps.albums.models.project import Project
from apps.core.models.series import Series
from apps.core.models.study import Study

ADMIN = 'is_admin'
"""Pseudo-permission of the album administrators: superusers, album stewards and project stewards."""

PERMISSIONS = (ADMIN, *AlbumMembership.GRANTABLE_PERMISSIONS)

LOCKED_DENIED = (AlbumMembership.Permissions.CAN_UPLOAD, AlbumMembership.Permissions.CAN_REMOVE)
"""Permissions no one holds on a frozen album or a folder (``Album.series_locked``): those that add series to it (upload,
copy into it, STOW-RS, external viewer) or remove them."""


def visible_albums(user: AbstractBaseUser) -> QuerySet[Album]:
    return Album.objects.visible_to(user)


def visible_projects(user: AbstractBaseUser) -> QuerySet[Project]:
    return Project.objects.visible_to(user)


def albums_where(user: AbstractBaseUser, permission: str) -> QuerySet[Album]:
    """Albums on which ``user`` holds ``permission``, in a single query: the QuerySet counterpart of ``has_album_permission``."""
    _check_permission(permission)
    if not user.is_authenticated:
        return Album.objects.none()
    albums = Album.objects.filter(frozen_at__isnull=True).exclude(category=Album.Category.FOLDER) if permission in LOCKED_DENIED else Album.objects.all()
    if user.is_superuser:
        return albums

    condition = Q(stewards=user) | Q(project__stewards=user)
    if permission != ADMIN:
        granted = AlbumMembership.granting(permission, 'memberships__')
        condition |= (Q(memberships__user=user) & granted) | (Q(memberships__group__in=user.groups.all()) & granted)
    return albums.filter(condition).distinct()


async def permission_flags(user: AbstractBaseUser, album: Album) -> dict[str, bool]:
    """Every permission of ``user`` on ``album`` (keys: ``PERMISSIONS``), in a single query, e.g. for the templates.

    ``LOCKED_DENIED`` is False for everyone on a frozen album or a folder.
    """
    flags = await _permission_flags(user, album)
    if album.series_locked:
        flags |= dict.fromkeys(LOCKED_DENIED, False)
    return flags


async def _permission_flags(user: AbstractBaseUser, album: Album) -> dict[str, bool]:
    if not user.is_authenticated:
        return dict.fromkeys(PERMISSIONS, False)
    if user.is_superuser:
        return dict.fromkeys(PERMISSIONS, True)

    memberships = AlbumMembership.objects.filter(Q(user=user) | Q(group__in=user.groups.all()), album=OuterRef('pk'))
    row = (
        await Album.objects.filter(pk=album.pk)
        .values(
            album_steward=Exists(Album.stewards.through.objects.filter(album=OuterRef('pk'), user=user)),
            project_steward=Exists(Project.stewards.through.objects.filter(project=OuterRef('project'), user=user)),
            **{permission: Exists(memberships.filter(AlbumMembership.granting(permission))) for permission in AlbumMembership.GRANTABLE_PERMISSIONS},
        )
        .aget()
    )

    is_admin = row['album_steward'] or row['project_steward']
    return {ADMIN: is_admin} | {permission: is_admin or row[permission] for permission in AlbumMembership.GRANTABLE_PERMISSIONS}


async def can_view_album(user: AbstractBaseUser, album: Album) -> bool:
    return await visible_albums(user).filter(pk=album.pk).aexists()


async def has_album_permission(user: AbstractBaseUser, album: Album, permission: str) -> bool:
    _check_permission(permission)
    return (await permission_flags(user, album))[permission]


async def grantable_permissions(user: AbstractBaseUser, album: Album) -> frozenset[str]:
    """Permissions ``user`` may grant or revoke on ``album``: the ones they hold, so every one for an administrator."""
    flags = await permission_flags(user, album)
    return frozenset(permission for permission in AlbumMembership.GRANTABLE_PERMISSIONS if flags[permission])


async def is_project_admin(user: AbstractBaseUser, project: Project) -> bool:
    """Project administrators are the superusers and the project stewards."""
    if not user.is_authenticated:
        return False
    return user.is_superuser or await project.stewards.filter(pk=user.pk).aexists()


def can_create_project(user: AbstractBaseUser) -> bool:
    """Any signed-in user may create a project; they choose its stewards."""
    return user.is_authenticated


async def get_album_for(user: AbstractBaseUser, album_id: str | None, permission: str | None = None) -> Album:
    """Album ``album_id`` (with its project), provided ``user`` sees it (else Http404) and holds ``permission`` (else PermissionDenied)."""
    try:
        album = await visible_albums(user).select_related('project').aget(album_id=album_id)
    except Album.DoesNotExist:
        raise Http404(f"Album with the associated ID: '{album_id}' doesn't exist.") from None
    if permission is not None and not await has_album_permission(user, album, permission):
        raise PermissionDenied
    return album


async def get_project_for(user: AbstractBaseUser, project_id: int, admin: bool = False) -> Project:
    """Project ``project_id``, provided ``user`` sees it (else Http404) and, if ``admin``, administers it (else PermissionDenied)."""
    try:
        project = await visible_projects(user).aget(id=project_id)
    except Project.DoesNotExist:
        raise Http404(f"Project with the associated ID: '{project_id}' doesn't exist.") from None
    if admin and not await is_project_admin(user, project):
        raise PermissionDenied
    return project


async def holds_on_visible_ancestors(user: AbstractBaseUser, album: Album, permission: str) -> bool:
    """Whether ``user`` holds ``permission`` on every ancestor of ``album`` they see: the parent albums whose series ``album``
    shows them. True for a root album, and for a sub-album whose parents they don't see (it then shows its own series only).
    """
    _check_permission(permission)
    ancestor_ids = (await visible_lineage_ids(user, album))[1:]
    if not ancestor_ids:
        return True
    return await albums_where(user, permission).filter(pk__in=ancestor_ids).acount() == len(ancestor_ids)


async def holds_on_visible_lineage(user: AbstractBaseUser, album: Album, permission: str) -> bool:
    """Whether ``user`` holds ``permission`` on ``album`` and on every ancestor of it they see: on every album whose series
    ``album`` shows them (``series_scope``), e.g. for a token that reads them all."""
    return await has_album_permission(user, album, permission) and await holds_on_visible_ancestors(user, album, permission)


async def visible_lineage_ids(user: AbstractBaseUser, album: Album) -> list[int]:
    """Id of ``album``, then of its ancestors ``user`` can see, nearest first: the albums whose series ``album`` shows them.

    An ancestor the user cannot see lends nothing: a steward of a sub-album who does not see its parent only gets the
    sub-album's own series.
    """
    lineage = album.lineage_ids
    if len(lineage) == 1:
        return lineage
    visible_ids = {pk async for pk in visible_albums(user).filter(pk__in=lineage[1:]).values_list('pk', flat=True)}
    return [album.pk, *(pk for pk in lineage[1:] if pk in visible_ids)]


async def series_scope(user: AbstractBaseUser, album: Album, *, inherited: bool = True) -> QuerySet[Series]:
    """The series ``album`` shows ``user``: its own and, unless ``inherited`` is False, those of its ancestors they can see.

    Reads (listing, thumbnails, viewer, REST API, DICOMweb) go through this scope; writes (upload, removal, being a copy
    destination) only touch ``album.series``. A series held by several albums of the lineage comes once.
    """
    if not inherited or album.parent_id is None:
        return album.series.all()
    album_ids = await visible_lineage_ids(user, album)
    return Series.objects.filter(pk__in=Album.series.through.objects.filter(album_id__in=album_ids).values('series_id'))


async def permitted_series_scope(user: AbstractBaseUser, album: Album, permission: str, *, inherited: bool = True) -> QuerySet[Series]:
    """The series of ``series_scope`` on which ``user`` may act with ``permission``, for bulk reads of a whole album (CSV and Excel exports, freezing).

    The rule of ``scoped_series``'s ``permitted``: the album's own series (holding ``permission`` on ``album`` is
    ``get_album_for``'s job) and the inherited series held by a visible ancestor on which ``user`` holds ``permission``.
    """
    _check_permission(permission)
    if not inherited or album.parent_id is None:
        return album.series.all()
    ancestor_ids = (await visible_lineage_ids(user, album))[1:]
    permitted_ancestors = albums_where(user, permission).filter(pk__in=ancestor_ids)
    held = Album.series.through.objects.filter(Q(album=album) | Q(album__in=permitted_ancestors))
    return Series.objects.filter(pk__in=held.values('series_id'))


async def scoped_series(
    user: AbstractBaseUser,
    album: Album,
    *,
    uids: Iterable[str] | None = None,
    orthanc_ids: Iterable[str] | None = None,
    permission: str | None = None,
) -> list[Series]:
    """Series of ``series_scope(user, album)`` with the given SeriesInstanceUIDs or Orthanc IDs; Http404 if any of them is outside it.

    Each series gets ``inherited``: True when ``album`` shows it from an ancestor without holding it. With ``permission``,
    each also gets ``permitted``: whether ``user`` may act on it. An own series is permitted (the permission on ``album``
    itself is ``get_album_for``'s job); an inherited series follows the rules of the album it comes from, and is permitted
    when ``user`` holds ``permission`` on an ancestor holding it. Ticking a study of a sub-album also selects its inherited
    series: views act on the permitted series and report the others, rather than failing the whole request.
    """
    if (uids is None) == (orthanc_ids is None):
        raise TypeError('Pass exactly one of uids or orthanc_ids.')
    if permission is not None:
        _check_permission(permission)
    field, ids = ('uid', set(uids)) if uids is not None else ('orthanc_id', set(orthanc_ids))

    held_by_album = Album.series.through.objects.filter(album=album, series=OuterRef('pk'))
    scope = await series_scope(user, album)
    series = [s async for s in scope.filter(**{f'{field}__in': ids}).annotate(inherited=~Exists(held_by_album))]
    if len(series) != len(ids):
        raise Http404('At least one of the requested series is not part of this album.')

    if permission is not None:
        inherited_ids = {s.pk for s in series if s.inherited}
        permitted_ids = set()
        if inherited_ids:
            ancestor_ids = album.ancestor_ids
            permitted_albums = albums_where(user, permission).filter(pk__in=ancestor_ids)
            permitted_ids = {pk async for pk in Series.objects.filter(pk__in=inherited_ids, album__in=permitted_albums).values_list('pk', flat=True).distinct()}
        for s in series:
            s.permitted = not s.inherited or s.pk in permitted_ids
    return series


async def scoped_study(user: AbstractBaseUser, album: Album, orthanc_id: str) -> Study:
    """Study ``orthanc_id``, provided at least one of its series is in ``series_scope(user, album)`` (else Http404)."""
    scope = await series_scope(user, album)
    try:
        return await Study.objects.filter(pk__in=scope.values('study_id')).aget(orthanc_id=orthanc_id)
    except Study.DoesNotExist:
        raise Http404(f"Study '{orthanc_id}' is not part of this album.") from None


def _check_permission(permission: str) -> None:
    if permission not in PERMISSIONS:
        raise ValueError(f"Unknown album permission: '{permission}'.")
