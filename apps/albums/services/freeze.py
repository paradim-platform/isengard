"""Freezing an album: a snapshot of what the album shows, as a new album whose series never change.

Freezing is a copy: the creator becomes the steward of the snapshot, with every permission on its series. An inherited
series is therefore only taken from a parent album on which the creator may copy data, as for ``copy_data_to_album``.

Local only: nothing is copied or changed in Orthanc. The snapshot links the existing series rows, which it then holds:
removing them from the source album, or deleting it, leaves them in the snapshot (see ``apps.albums.services.removal``).
No new instance of a frozen series is ingested afterwards (``apps.core.services.ingestion``).
"""

import logging
from collections.abc import Iterable

from asgiref.sync import sync_to_async
from django.contrib.auth.base_user import AbstractBaseUser
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from apps.albums.models.album import Album
from apps.albums.models.album_membership import AlbumMembership
from apps.albums.services import activity
from apps.albums.services.access import ADMIN, has_album_permission, permitted_series_scope
from apps.core.models.series import Series

logger = logging.getLogger(__name__)


async def freeze_album(user: AbstractBaseUser, source: Album, *, name: str, members: Iterable[AbstractBaseUser]) -> Album:
    """Freeze ``source`` into a new album named ``name``, and return it.

    The snapshot is a root album of the same project, frozen (``Album.frozen_at``), of the Snapshot category, with the
    description of ``source``. It holds the series ``source`` shows ``user`` and that ``user`` may copy: its own and those inherited
    from the parent albums ``user`` sees and holds ``can_copy_data`` on, never those of its sub-albums. ``user`` becomes
    its steward; ``members`` get a membership with no permission.
    The name must be free in the project (checked by ``FreezeAlbumForm``; the database constraint is the backstop).

    Raises PermissionDenied unless ``user`` administers ``source``, and for a frozen ``source`` or a folder: a folder holds no
    series of its own, its snapshot would only hold those of its parents, which freezing them gives.
    """
    if source.series_locked or not await has_album_permission(user, source, ADMIN):
        raise PermissionDenied
    scope = await permitted_series_scope(user, source, AlbumMembership.Permissions.CAN_COPY_DATA)
    snapshot, series_count = await sync_to_async(_create_snapshot)(user, source, name, scope, [m for m in members if m.pk != user.pk])
    await activity.touch_album(snapshot)
    logger.info("User '%s' froze album '%s' as album '%s' (%d series).", user.username, source.album_id, snapshot.album_id, series_count)
    return snapshot


def _create_snapshot(user: AbstractBaseUser, source: Album, name: str, scope: QuerySet[Series], members: list[AbstractBaseUser]) -> tuple[Album, int]:
    with transaction.atomic():
        # Read inside the transaction, next to the writes: a series removed meanwhile is not linked as a dangling row.
        series_ids = list(scope.values_list('pk', flat=True).distinct())
        snapshot = Album.objects.create(
            name=name,
            description=source.description,
            # The metadata of the dataset (FEAT-06) go with it: a snapshot is cited and shared as its source was.
            license=source.license,
            reference=source.reference,
            contact_email=source.contact_email,
            # The data are those of the source, as curated as they were when it was frozen.
            curation_state=source.curation_state,
            category=Album.Category.SNAPSHOT,
            project_id=source.project_id,
            public=False,
            frozen_at=timezone.now(),
        )
        # Straight into the link table: one query per thousand series, for albums of any size.
        Album.series.through.objects.bulk_create([Album.series.through(album_id=snapshot.pk, series_id=pk) for pk in series_ids], batch_size=1000)
        snapshot.stewards.add(user)
        snapshot.keywords.set(source.keywords.all())
        AlbumMembership.objects.bulk_create([AlbumMembership(album=snapshot, user=member) for member in members])
    return snapshot, len(series_ids)
