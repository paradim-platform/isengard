"""Copying series of an album into another album: the album page's "Copy" button and ``POST /api/v1/albums/{album_id}/copy/``.

A copy links the existing series rows to the destination album. Local only: nothing is copied, stored or changed in
Orthanc, which already holds the series; removing them later from either album never deletes them in Orthanc.

The callers check who may copy, through ``access.get_album_for``: ``can_copy_data`` on the source, ``can_upload`` on the
destination (never held on a frozen album or a folder). This module applies the rules of the copy itself:
- the destination is another album of the source's project: a copy never takes data out of its project (``CopyRefused``);
- only series the source shows the user are copied: a UID that is not one of them rejects the whole request (Http404,
  ``access.scoped_series``) before anything is linked;
- a series the source inherits from a parent album is the parent's data: it also requires ``can_copy_data`` on a parent
  album holding it, else it is left out (``not_permitted``);
- a series a parent album of the destination holds is already shown by the destination, and never linked to it
  (``already_shown``): a sub-album only holds its own results.
"""

import logging
from collections.abc import Iterable
from dataclasses import dataclass

from django.contrib.auth.base_user import AbstractBaseUser

from apps.albums.models.album import Album
from apps.albums.models.album_membership import AlbumMembership
from apps.albums.services import activity
from apps.albums.services.access import scoped_series
from apps.core.models.series import Series

logger = logging.getLogger(__name__)


class CopyRefused(Exception):
    """The destination cannot receive a copy of the source's series, whatever the series: ``message`` says why, in English."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class CopyResult:
    """What a copy did with each requested series, each list ordered by UID."""

    # Linked to the destination by this copy.
    copied: list[Series]
    # Already held by the destination: nothing to do.
    already_held: list[Series]
    # Held by a parent album of the destination, which therefore already shows them: not linked.
    already_shown: list[Series]
    # Inherited by the source from a parent album on which the user does not hold can_copy_data: not linked.
    not_permitted: list[Series]

    @property
    def in_destination(self) -> list[Series]:
        """The requested series the destination now holds: copied, or held already."""
        return sorted([*self.copied, *self.already_held], key=lambda s: s.uid)


def _by_uid(series: Iterable[Series]) -> list[Series]:
    return sorted(series, key=lambda s: s.uid)


async def copy_series(user: AbstractBaseUser, source: Album, destination: Album, uids: Iterable[str]) -> CopyResult:
    """Links to ``destination`` the series of ``source`` with the SeriesInstanceUIDs ``uids`` that ``user`` may copy.

    ``source`` and ``destination`` come from ``access.get_album_for`` with ``can_copy_data`` and ``can_upload``. Raises
    CopyRefused if ``destination`` is ``source`` or belongs to another project, and Http404 if one of ``uids`` is not a series
    ``source`` shows ``user``; nothing is linked then.
    """
    if destination.project_id != source.project_id:
        raise CopyRefused('The destination album must belong to the project of the album.')
    if destination.pk == source.pk:
        raise CopyRefused('The destination album is the album itself.')
    selected = await scoped_series(user, source, uids=set(uids), permission=AlbumMembership.Permissions.CAN_COPY_DATA)

    permitted = [s for s in selected if s.permitted]
    already_shown_ids = await destination.aheld_by_ancestors(s.pk for s in permitted)
    candidates = [s for s in permitted if s.pk not in already_shown_ids]
    already_held_ids = {pk async for pk in destination.series.filter(pk__in=[s.pk for s in candidates]).values_list('pk', flat=True)}

    result = CopyResult(
        copied=_by_uid(s for s in candidates if s.pk not in already_held_ids),
        already_held=_by_uid(s for s in candidates if s.pk in already_held_ids),
        already_shown=_by_uid(s for s in permitted if s.pk in already_shown_ids),
        not_permitted=_by_uid(s for s in selected if not s.permitted),
    )
    if result.copied:
        await destination.series.aadd(*result.copied)
        await activity.touch_album(destination)
        logger.info("User '%s' copied the series %s from album '%s' to album '%s'.", user.get_username(), [s.uid for s in result.copied], source.name, destination.name)
    return result
