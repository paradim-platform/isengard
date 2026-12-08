"""Duplicating an album into a new album of its project, for the project stewards: the album page's "Duplicate" button, the
row action of the project page, and ``POST /api/v1/albums/{album_id}/duplicate/``.

A duplicate links the existing series rows to new albums, as a copy of series (``series_copy``) or a freeze (``freeze``)
does. Local only: nothing is copied, stored or changed in Orthanc, which already holds the series; removing them later from
the duplicate or from its original never deletes them in Orthanc (``removal``).

The three ways to duplicate (``Mode``), the last two for a sub-album only:
- ``ALBUM``: a root album holding the series the album holds itself. All of a root album; only the sub-album's own data,
  without what it inherits from its parent albums, for a sub-album;
- ``MERGED``: a root album holding the sub-album's series and those it inherits from its parent albums, all in one album;
- ``LINEAGE``: the same tree. A copy of each parent album, root first, each a sub-album of the previous one and holding the
  series of its original, then the copy of the sub-album under them: the new sub-album shows what the original showed.

Each copy takes the description, keywords, licence, reference, contact and category of its original. The rights are never
copied: no membership, no steward and no token of the original; a copy is private and its creator becomes its steward, as
for any album they create. A copy is never frozen either: the copy of a frozen album is a live album, which takes the
category chosen for the duplicate (Snapshot is the category of the frozen albums only). A copy holds series, so it is never a
folder either; a folder itself is not duplicated (it holds no series, and its sub-albums are not copied), but a parent folder
is copied as an empty folder (``LINEAGE``). The sub-albums of the album are not duplicated, only its parents (``LINEAGE``).

Only the project stewards and the superusers duplicate an album: they administer every album of the project, whose series
are therefore all theirs to copy. The duplicate stays in the project of its original: a copy never takes data out of its
project.
"""

import itertools
import logging
from dataclasses import dataclass
from enum import StrEnum

from asgiref.sync import sync_to_async
from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Count, QuerySet
from django.utils.translation import gettext as _

from apps.albums.forms.fields import album_steward_queryset
from apps.albums.models.album import Album
from apps.albums.models.album_membership import AlbumMembership
from apps.albums.services import activity
from apps.albums.services.access import is_project_admin, permitted_series_scope
from apps.core.models.series import Series

logger = logging.getLogger(__name__)

NAME_MAX_LENGTH = Album._meta.get_field('name').max_length


class Mode(StrEnum):
    """How to duplicate an album: see the module's docstring."""

    ALBUM = 'album'
    MERGED = 'merged'
    LINEAGE = 'lineage'


class DuplicationRefused(Exception):
    """A duplicate that cannot be made: ``conflict`` when a name is taken in the project, ``message`` says why, in English."""

    def __init__(self, message: str, conflict: bool = False):
        super().__init__(message)
        self.message = message
        self.conflict = conflict


@dataclass(frozen=True)
class Duplicate:
    """The albums a duplication created."""

    # The copy of the album.
    album: Album
    # The copies of its parent albums, root first, of which ``album`` is the last sub-album: in ``LINEAGE`` mode only.
    parents: list[Album]
    # The links created between the copies and the series, all copies together.
    series_count: int

    @property
    def created(self) -> list[Album]:
        """Every album created, root first."""
        return [*self.parents, self.album]


@dataclass(frozen=True)
class Preview:
    """What each mode would copy from an album, for the duplicate page."""

    # The parent albums, root first, each with ``series_count``: the number of series it holds itself.
    parents: list[Album]
    # The series the album holds itself (``ALBUM``).
    own_series_count: int
    # The series the album shows, its parents' included, each once (``MERGED``).
    merged_series_count: int

    @property
    def lineage_series_count(self) -> int:
        """The links of the copied tree (``LINEAGE``): the series of each album of the lineage, once per album holding it."""
        return self.own_series_count + sum(parent.series_count for parent in self.parents)


def default_copy_name(name: str, taken: set[str]) -> str:
    """A free name for the copy of the album ``name``: "<name> (copy)", or "<name> (copy 2)", ... when it is in ``taken``.

    In the active language: the web page proposes it, its user can change it. ``name`` is shortened to fit the field.
    """
    for number in itertools.count(1):
        template = _('%(name)s (copy)') if number == 1 else _('%(name)s (copy %(number)d)')
        overflow = len(template % {'name': name, 'number': number}) - NAME_MAX_LENGTH
        candidate = template % {'name': name[: len(name) - overflow] if overflow > 0 else name, 'number': number}
        if candidate not in taken:
            return candidate


async def taken_names(project_id: int) -> set[str]:
    """The names of the root albums of the project: the root copy (the copy of the album, or of its root album in ``LINEAGE``)
    takes none of them. The other copies of ``LINEAGE`` are sub-albums of new albums: no existing album is their sibling."""
    return {name async for name in Album.objects.siblings(project_id, None).values_list('name', flat=True)}


async def parent_albums(album: Album) -> list[Album]:
    """The parent albums of ``album``, root first, each with ``series_count``: the number of series it holds itself."""
    if not album.parent_id:
        return []
    ancestors = Album.objects.filter(pk__in=album.ancestor_ids).annotate(series_count=Count('series', distinct=True)).prefetch_related('keywords')
    by_pk = {ancestor.pk: ancestor async for ancestor in ancestors}
    return [by_pk[pk] for pk in reversed(album.ancestor_ids)]


async def preview(user: AbstractBaseUser, album: Album) -> Preview:
    """What duplicating ``album`` would copy in each mode, for ``user``, a project steward."""
    parents = await parent_albums(album)
    merged = await _series_of(user, album, Mode.MERGED)
    return Preview(parents=parents, own_series_count=await album.series.acount(), merged_series_count=await merged.acount())


async def duplicate_album(
    user: AbstractBaseUser,
    source: Album,
    *,
    name: str,
    mode: Mode = Mode.ALBUM,
    category: str | None = None,
    parent_names: dict[str, str] | None = None,
) -> Duplicate:
    """Duplicate ``source`` (from ``access.get_album_for``) as ``mode`` says, its copy named ``name``, and return what was created.

    ``category`` is the category of the copy of ``source``: by default the category of ``source``, required for a frozen
    album (whose Snapshot category no live album takes); the copy of a frozen parent album (``LINEAGE``) takes it too. It is
    never Folder: a copy holds series.
    ``parent_names`` (``LINEAGE``) maps the ``album_id`` of parent albums to the names of their copies; a parent left out
    gets ``default_copy_name``.

    Raises PermissionDenied unless ``user`` administers the project of ``source``, and DuplicationRefused for a folder
    ``source``, an unknown mode, a mode a root album does not have, ``parent_names`` outside ``LINEAGE``, an unknown category or parent album, or a name
    that is empty, taken in the project (``conflict``) or given to two copies. Nothing is created then.
    """
    project = source.project
    if not await is_project_admin(user, project):
        raise PermissionDenied
    try:
        mode = Mode(mode)
    except ValueError:
        raise DuplicationRefused(f"Unknown mode '{mode}': choose one of {', '.join(Mode)}.") from None
    if parent_names and mode != Mode.LINEAGE:
        raise DuplicationRefused("The names of the parents' copies only go with the 'lineage' mode.")
    if mode != Mode.ALBUM and source.parent_id is None:
        raise DuplicationRefused(f"The '{mode}' mode duplicates a sub-album with its parent albums: this album has none.")
    if source.is_folder:
        raise DuplicationRefused('A folder holds no studies: duplicate its sub-albums instead.')
    category = category or source.category
    if category not in Album.Category.with_series():
        raise DuplicationRefused('Choose the category of the copy: a copy holds studies, so it is neither a Snapshot nor a Folder.')

    parents = await parent_albums(source) if mode == Mode.LINEAGE else []
    names = _copy_names(source, name, parents, parent_names or {}, await taken_names(project.pk))
    plan = [(parent, names[parent.pk], parent.category if parent.category in Album.Category.selectable() else category, parent.series.all()) for parent in parents]
    plan.append((source, names[source.pk], category, await _series_of(user, source, mode)))

    is_steward = await album_steward_queryset(project).filter(pk=user.pk).aexists()
    try:
        created = await sync_to_async(_create_copies)(plan, project.pk, user if is_steward else None)
    except IntegrityError as error:
        # The names were free when checked: a root album took the root copy's meanwhile (the unique root album name constraint).
        raise DuplicationRefused('An album with one of these names was created meanwhile in this project.', conflict=True) from error

    for copy, series_count in created:
        if series_count:
            await activity.touch_album(copy)
    albums = [copy for copy, _ in created]
    duplicate = Duplicate(album=albums[-1], parents=albums[:-1], series_count=sum(count for _, count in created))
    logger.info(
        "User '%s' duplicated album '%s' (%s) as album(s) %s (%d series links).",
        user.get_username(),
        source.album_id,
        mode,
        [album.album_id for album in albums],
        duplicate.series_count,
    )
    return duplicate


async def _series_of(user: AbstractBaseUser, source: Album, mode: Mode) -> QuerySet[Series]:
    """The series the copy of ``source`` holds: its own, or (``MERGED``) also those it inherits from its parent albums."""
    if mode == Mode.MERGED:
        # A project steward holds can_copy_data on every album of the project: every inherited series is permitted.
        return await permitted_series_scope(user, source, AlbumMembership.Permissions.CAN_COPY_DATA)
    return source.series.all()


def _copy_names(source: Album, name: str, parents: list[Album], parent_names: dict[str, str], taken: set[str]) -> dict[int, str]:
    """The name of the copy of each album, by pk: ``name`` for ``source``, ``parent_names`` or a default for its ``parents``."""
    unknown = set(parent_names) - {parent.album_id for parent in parents}
    if unknown:
        raise DuplicationRefused(f'Not a parent album of the album: {", ".join(sorted(unknown))}.')
    names: dict[int, str] = {}
    # The copy that is a root album of the project: the only one with siblings, the root albums whose names are ``taken``.
    root_pk = parents[0].pk if parents else source.pk
    given_names = [(source.pk, name), *((parent.pk, parent_names[parent.album_id]) for parent in parents if parent.album_id in parent_names)]
    for pk, given in given_names:
        given = given.strip()
        if not given:
            raise DuplicationRefused('The name of a copy cannot be empty.')
        if len(given) > NAME_MAX_LENGTH:
            raise DuplicationRefused(f'The name of a copy has {NAME_MAX_LENGTH} characters at most.')
        if pk == root_pk and given in taken:
            raise DuplicationRefused(f"An album named '{given}' already exists in this project.", conflict=True)
        if given in names.values():
            raise DuplicationRefused(f"Two copies cannot both be named '{given}'.")
        names[pk] = given
    # The defaults avoid the names of the project and those given above.
    used = taken | set(names.values())
    for parent in parents:
        if parent.pk not in names:
            names[parent.pk] = default_copy_name(parent.name, used)
            used.add(names[parent.pk])
    return names


def _create_copies(plan: list[tuple[Album, str, str, QuerySet[Series]]], project_id: int, steward: AbstractBaseUser | None) -> list[tuple[Album, int]]:
    """Create the copies of ``plan`` (original, name, category, series), root first, each a sub-album of the previous one, in
    one transaction; return each copy with the number of series linked to it."""
    created = []
    with transaction.atomic():
        parent = None
        for original, name, category, scope in plan:
            # Read inside the transaction, next to the writes: a series removed meanwhile is not linked as a dangling row.
            series_ids = list(scope.values_list('pk', flat=True).distinct())
            copy = Album.objects.create(
                name=name,
                description=original.description,
                license=original.license,
                reference=original.reference,
                contact_email=original.contact_email,
                # The same data, as curated as their original's.
                curation_state=original.curation_state,
                category=category,
                project_id=project_id,
                parent=parent,
                # The rights are not copied: the visibility is one of them.
                public=False,
            )
            # Straight into the link table: one query per thousand series, for albums of any size.
            Album.series.through.objects.bulk_create([Album.series.through(album_id=copy.pk, series_id=pk) for pk in series_ids], batch_size=1000)
            copy.keywords.set(original.keywords.all())
            if steward is not None:
                copy.stewards.add(steward)
            created.append((copy, len(series_ids)))
            parent = copy
    return created
