"""Album member endpoints: list the access table of an album, add members to it, change their permissions and remove them.

The rules of the access table of the album's settings page (``apps.albums.services.members``): the caller needs
``can_manage_members`` on the album; a new member must already be a member of the project, or of the parent album for a
sub-album, unless a project administrator adds them, who makes them members of the parent albums too; whoever does not
administer the album only grants or revokes the permissions they hold themselves; removing a member also removes them from
the sub-albums. The stewards are changed on the settings page only.
"""

from django.contrib.auth import get_user_model
from django.shortcuts import aget_object_or_404
from ninja import Router
from ninja.errors import HttpError

from apps.albums.models.album_membership import AlbumMembership
from apps.albums.services import members
from apps.albums.services.access import get_album_for
from apps.api.auth import SCOPE_ALBUM_MEMBERS_WRITE, required_token, token_user
from apps.api.v1.schemas import ErrorOut, MemberIn, MemberOut, MemberPermissionsIn

router = Router(tags=['Album members'])

User = get_user_model()

STATUS = {members.MemberRefused.FORBIDDEN: 403, members.MemberRefused.NOT_FOUND: 404, members.MemberRefused.CONFLICT: 409, members.MemberRefused.INVALID: 422}


def _refused(refused: members.MemberRefused) -> HttpError:
    return HttpError(STATUS[refused.reason], refused.message)


@router.get(
    '/{album_id}/members/',
    response={200: list[MemberOut], 401: ErrorOut, 403: ErrorOut, 404: ErrorOut},
    summary='List the members of an album',
)
async def list_album_members(request, album_id: str):
    """Return the access table of the album: its stewards, who hold every permission, then its members with their
    permissions, then the group memberships kept from before groups were set aside.

    Requires ``can_manage_members`` on the album, as its settings page. The stewards of the project, who administer every
    album of it, are listed by the project's settings page.
    """
    album = await get_album_for(token_user(request), album_id, AlbumMembership.Permissions.CAN_MANAGE_MEMBERS)
    return await members.list_members(album)


@router.post(
    '/{album_id}/members/',
    response={201: MemberOut, 401: ErrorOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut, 422: ErrorOut},
    summary='Add a member to an album',
)
async def add_album_member(request, album_id: str, payload: MemberIn):
    """Make a user (by username or email address) a member of the album, with ``permissions``.

    Requires a token (an access token: with the ``album-members:write`` scope) and ``can_manage_members`` on the album. The
    user must already be a member of the project, or of the parent album for a sub-album (422). A project administrator
    (a steward of the project, a superuser) adds any member of the project to a sub-album: the user also becomes a member,
    without any permission, of each parent album they are neither a member nor a steward of yet. Whoever does not
    administer the album only grants the permissions they hold (403). A steward, or a member already, answers 409: change
    a member's permissions with ``PATCH /albums/{album_id}/members/{user_id}/``. No one holds ``can_upload`` and
    ``can_remove`` on a frozen album or a folder (422).
    """
    required_token(request, SCOPE_ALBUM_MEMBERS_WRITE)
    user = token_user(request)
    album = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_MANAGE_MEMBERS)
    try:
        target = await members.find_user(payload.user.strip())
        return 201, await members.add_member(user, album, target, [permission.value for permission in payload.permissions])
    except members.MemberRefused as refused:
        raise _refused(refused) from refused


@router.patch(
    '/{album_id}/members/{user_id}/',
    response={200: MemberOut, 401: ErrorOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut, 422: ErrorOut},
    summary='Grant and revoke permissions of a member',
)
async def change_album_member_permissions(request, album_id: str, user_id: int, payload: MemberPermissionsIn):
    """Grant the permissions of ``grant`` and revoke those of ``revoke`` to a member of the album; the others are kept.

    Requires a token (an access token: with the ``album-members:write`` scope) and ``can_manage_members`` on the album.
    Whoever does not administer the album only grants or revokes the permissions they hold (403). A user who is not a
    member answers 422, a steward 409: a steward holds every permission. A member without any permission left still sees
    the album, until removed with ``DELETE /albums/{album_id}/members/{user_id}/``.
    """
    required_token(request, SCOPE_ALBUM_MEMBERS_WRITE)
    user = token_user(request)
    album = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_MANAGE_MEMBERS)
    target = await aget_object_or_404(User, pk=user_id, is_active=True)
    try:
        return await members.change_permissions(
            user, album, target, grant=[permission.value for permission in payload.grant], revoke=[permission.value for permission in payload.revoke]
        )
    except members.MemberRefused as refused:
        raise _refused(refused) from refused


@router.delete(
    '/{album_id}/members/{user_id}/',
    response={204: None, 401: ErrorOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary='Remove a member from an album',
)
async def remove_album_member(request, album_id: str, user_id: int):
    """Remove a member from the album and from its sub-albums, as the trash of the album's settings page.

    Requires a token (an access token: with the ``album-members:write`` scope) and ``can_manage_members`` on the album,
    whatever the permissions of the member. A user who is not a member answers 404, a steward 409: the stewards are
    changed on the settings page. The member keeps what they see otherwise (a public album, the project's other albums);
    the album tokens they created follow their access on every request.
    """
    required_token(request, SCOPE_ALBUM_MEMBERS_WRITE)
    user = token_user(request)
    album = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_MANAGE_MEMBERS)
    target = await aget_object_or_404(User, pk=user_id)
    try:
        await members.remove_member(user, album, target)
    except members.MemberRefused as refused:
        raise _refused(refused) from refused
    return 204, None
