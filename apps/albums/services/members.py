"""The members of an album and their permissions, for the REST API: the rules of the access table of the settings page.

- Whoever holds ``can_manage_members`` manages the members; callers check it with ``access.get_album_for``.
- A new member must already be a member of the project, or of the parent album for a sub-album (``member_candidates``):
  a sub-album's members are a subset of its parent's. A project administrator (a project steward, a superuser), who
  administers every album of the project, adds any member of the project to a sub-album: the new member also becomes a
  member of each parent album they are not a member of yet, without any permission (``join_parent_albums``), so that the
  subset rule still holds.
- Whoever is not an administrator of the album only grants or revokes the permissions they hold themselves
  (``access.grantable_permissions``).
- No one holds ``access.LOCKED_DENIED`` on a frozen album or a folder: they are neither granted nor revoked there.
- The stewards administer the album and hold every permission: they are not members, and are set by an administrator on
  the settings page only.
- Removing a member also removes their memberships of the album's sub-albums, as the settings page does: a sub-album's
  members are a subset of its parent's.

Only memberships of users are managed here; the group memberships kept from before groups were set aside are listed.
Local only: nothing changes in Orthanc.
"""

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field

from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import IntegrityError, transaction
from django.db.models import Q, QuerySet

from apps.albums.models.album import Album
from apps.albums.models.album_membership import AlbumMembership
from apps.albums.models.project_membership import ProjectMembership
from apps.albums.services.access import LOCKED_DENIED, grantable_permissions, is_project_admin

logger = logging.getLogger(__name__)

User = get_user_model()


class MemberRefused(Exception):
    """A change of the members refused: ``reason`` is ``FORBIDDEN``, ``NOT_FOUND``, ``CONFLICT`` or ``INVALID``, ``message`` says why, in English."""

    FORBIDDEN, NOT_FOUND, CONFLICT, INVALID = 'forbidden', 'not found', 'conflict', 'invalid'

    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.message = message
        self.reason = reason


@dataclass
class Member:
    """A row of the album's access table: a user (steward or member) or a kept group membership."""

    user: AbstractBaseUser | None = None
    group: str | None = None
    steward: bool = False
    # The permissions the row holds on the album, in the order of AlbumMembership.GRANTABLE_PERMISSIONS.
    permissions: list[str] = field(default_factory=list)


def applicable_permissions(album: Album) -> tuple[str, ...]:
    """The permissions that can be held on ``album``: all of them, but ``LOCKED_DENIED`` on a frozen album or a folder."""
    return tuple(name for name in AlbumMembership.GRANTABLE_PERMISSIONS if not (album.series_locked and name in LOCKED_DENIED))


def member_candidates(album: Album, *, joins_parent_albums: bool = False) -> QuerySet:
    """The ids (``values('pk')``) of the users who may become members of ``album``: the members of its project, or of its
    parent album for a sub-album (album ⊆ parent).

    ``joins_parent_albums``: the members are added by a project administrator, who makes them members of the parent albums
    too (``join_parent_albums``). The members of the project may then join a sub-album as well.
    """
    project_members = Q(pk__in=ProjectMembership.objects.filter(project_id=album.project_id, user__isnull=False).values('user'))
    if not album.parent_id:
        return User.objects.filter(project_members).values('pk')
    parent_members = Q(pk__in=AlbumMembership.objects.filter(album_id=album.parent_id, user__isnull=False).values('user'))
    return User.objects.filter(parent_members | project_members if joins_parent_albums else parent_members).values('pk')


def join_parent_albums(album: Album, user_ids: Iterable[int]) -> list[AlbumMembership]:
    """Make the users ``user_ids``, just made members of ``album`` by a project administrator, members of each of its parent
    albums too, without any permission: they see it, as a member of a sub-album sees its parent, and may do nothing more.

    Where a user already has access, nothing changes: a membership of their own (whatever its permissions) or a stewardship
    of the parent album, or of the project, is kept as it is. A membership through a group is not one of their own: they
    get a row. Returns the memberships created. Synchronous: call it inside the transaction that adds the users to
    ``album``. Local only: nothing changes in Orthanc.
    """
    parent_ids, user_ids = album.ancestor_ids, set(user_ids)
    if not parent_ids or not user_ids:
        return []
    project_stewards = set(User.objects.filter(pk__in=user_ids, stewarded_projects=album.project_id).values_list('pk', flat=True))
    has_access = set(AlbumMembership.objects.filter(album_id__in=parent_ids, user_id__in=user_ids).values_list('album_id', 'user_id'))
    has_access |= set(Album.stewards.through.objects.filter(album_id__in=parent_ids, user_id__in=user_ids).values_list('album_id', 'user_id'))
    created = AlbumMembership.objects.bulk_create(
        AlbumMembership(album_id=parent_id, user_id=user_id)
        for parent_id in reversed(parent_ids)  # root first
        for user_id in sorted(user_ids - project_stewards)
        if (parent_id, user_id) not in has_access
    )
    if created:
        logger.info("Made %s members of the parent albums of album '%s' (%d memberships, no permission).", sorted({m.user_id for m in created}), album.album_id, len(created))
    return created


async def find_user(identifier: str) -> AbstractBaseUser:
    """The active user whose username, or else email address (whatever its case), is ``identifier``; raises MemberRefused."""
    users = User.objects.filter(is_active=True)
    if user := await users.filter(username=identifier).afirst():
        return user
    matches = [user async for user in users.filter(email__iexact=identifier)[:2]]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise MemberRefused(f"Several users have the email address '{identifier}': give the username.", MemberRefused.INVALID)
    raise MemberRefused(f"No active user has the username or email address '{identifier}'.", MemberRefused.INVALID)


async def list_members(album: Album) -> list[Member]:
    """The stewards of ``album``, then its user members, by username, then its kept group memberships."""
    applicable = applicable_permissions(album)
    stewards = [user async for user in album.stewards.order_by('username')]
    steward_ids = {user.pk for user in stewards}
    rows = [Member(user=user, steward=True, permissions=list(applicable)) for user in stewards]
    async for membership in album.memberships.select_related('user', 'group').order_by('user__username', 'group__name'):
        if membership.user_id in steward_ids:
            continue  # A steward holds every permission: their membership row, if any, gives them nothing more.
        granted = [name for name in applicable if membership.holds(name)]
        rows.append(Member(user=membership.user, group=membership.group.name if membership.group_id else None, permissions=granted))
    return rows


async def member(album: Album, target: AbstractBaseUser) -> Member | None:
    """The row of ``target`` in the access table of ``album``; None when they are neither a steward nor a member."""
    return next((row for row in await list_members(album) if row.user is not None and row.user.pk == target.pk), None)


async def add_member(user: AbstractBaseUser, album: Album, target: AbstractBaseUser, permissions: Iterable[str]) -> Member:
    """Make ``target`` a member of ``album`` with ``permissions``, for ``user`` who holds ``can_manage_members`` on it."""
    permissions = set(permissions)
    await _check_changes(user, album, permissions)
    if await album.stewards.filter(pk=target.pk).aexists():
        raise MemberRefused(f"'{target.get_username()}' is a steward of the album: they hold every permission.", MemberRefused.CONFLICT)
    if await album.memberships.filter(user=target).aexists():
        raise MemberRefused(f"'{target.get_username()}' is already a member of the album: change their permissions instead.", MemberRefused.CONFLICT)
    # A project administrator makes a member of the project a member of the parent albums too.
    joins_parent_albums = bool(album.parent_id) and await is_project_admin(user, album.project)
    if not await User.objects.filter(pk__in=member_candidates(album, joins_parent_albums=joins_parent_albums), id=target.pk).aexists():
        where = 'the parent album' if album.parent_id and not joins_parent_albums else 'the project'
        raise MemberRefused(f"'{target.get_username()}' must first be a member of {where}.", MemberRefused.INVALID)
    try:
        await sync_to_async(_create_membership)(album, target, permissions, joins_parent_albums)
    except IntegrityError:
        # Added meanwhile by another request.
        raise MemberRefused(f"'{target.get_username()}' is already a member of the album: change their permissions instead.", MemberRefused.CONFLICT) from None
    logger.info("User '%s' made '%s' a member of album '%s' with %s.", user.get_username(), target.get_username(), album.album_id, sorted(permissions))
    return await member(album, target)


def _create_membership(album: Album, target: AbstractBaseUser, permissions: set[str], joins_parent_albums: bool) -> None:
    """The membership of ``target`` and, if ``joins_parent_albums``, those of the parent albums, together or not at all."""
    with transaction.atomic():
        AlbumMembership.objects.create(album=album, user=target, **dict.fromkeys(permissions, True))
        if joins_parent_albums:
            join_parent_albums(album, [target.pk])


async def change_permissions(user: AbstractBaseUser, album: Album, target: AbstractBaseUser, *, grant: Iterable[str] = (), revoke: Iterable[str] = ()) -> Member:
    """Grant and revoke permissions of ``target``, a member of ``album``, for ``user`` who holds ``can_manage_members`` on it.

    A member without any permission left still sees the album: they stay a member until removed on the settings page.
    """
    grant, revoke = set(grant), set(revoke)
    if both := grant & revoke:
        raise MemberRefused(f'Both granted and revoked: {", ".join(sorted(both))}.', MemberRefused.INVALID)
    await _check_changes(user, album, grant | revoke)
    membership = await album.memberships.filter(user=target).afirst()
    if await album.stewards.filter(pk=target.pk).aexists():
        raise MemberRefused(f"'{target.get_username()}' is a steward of the album: they hold every permission.", MemberRefused.CONFLICT)
    if membership is None:
        raise MemberRefused(f"'{target.get_username()}' is not a member of the album.", MemberRefused.INVALID)
    # An implied permission (can_access_metadata) is held as long as the one implying it (can_download) is.
    for implied, by in AlbumMembership.IMPLIED_PERMISSIONS.items():
        if implied in revoke and by not in revoke and (by in grant or getattr(membership, by)):
            raise MemberRefused(f'{implied} comes with {by}: revoke {by} too.', MemberRefused.INVALID)
    for name in grant:
        setattr(membership, name, True)
    for name in revoke:
        setattr(membership, name, False)
    if grant | revoke:
        await membership.asave(update_fields=sorted(grant | revoke))
    logger.info("User '%s' granted %s and revoked %s to '%s' on album '%s'.", user.get_username(), sorted(grant), sorted(revoke), target.get_username(), album.album_id)
    return await member(album, target)


async def remove_member(user: AbstractBaseUser, album: Album, target: AbstractBaseUser) -> int:
    """Remove ``target`` from the members of ``album`` and of its sub-albums, for ``user`` who holds ``can_manage_members`` on
    it, as the trash of the settings page; returns the number of memberships removed, the album's included.

    The album tokens ``target`` created stop reading what they no longer see on their next request: a token follows its
    creator's access. Local only: nothing changes in Orthanc.
    """
    if await album.stewards.filter(pk=target.pk).aexists():
        raise MemberRefused(f"'{target.get_username()}' is a steward of the album: the stewards are changed on its settings page.", MemberRefused.CONFLICT)
    if not await album.memberships.filter(user=target).aexists():
        raise MemberRefused(f"'{target.get_username()}' is not a member of the album.", MemberRefused.NOT_FOUND)
    removed, _ = await AlbumMembership.objects.filter(album_id__in=[album.pk, *await album.adescendant_ids()], user=target).adelete()
    logger.info("User '%s' removed '%s' from album '%s' and its sub-albums (%d memberships).", user.get_username(), target.get_username(), album.album_id, removed)
    return removed


async def _check_changes(user: AbstractBaseUser, album: Album, permissions: set[str]) -> None:
    """``user`` may grant or revoke each of ``permissions`` on ``album``; raises MemberRefused otherwise."""
    if unknown := permissions - set(AlbumMembership.GRANTABLE_PERMISSIONS):
        raise MemberRefused(f'Unknown permissions: {", ".join(sorted(unknown))}.', MemberRefused.INVALID)
    if locked := sorted(permissions - set(applicable_permissions(album))):
        raise MemberRefused(f'No one holds {", ".join(locked)} on a {"folder" if album.is_folder else "frozen album"}.', MemberRefused.INVALID)
    if not_held := sorted(permissions - await grantable_permissions(user, album)):
        raise MemberRefused(f'You may only grant or revoke the permissions you hold yourself: {", ".join(not_held)}.', MemberRefused.FORBIDDEN)
