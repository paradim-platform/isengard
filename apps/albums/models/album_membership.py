from django.conf import settings
from django.contrib.auth.models import Group
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from .album import Album


class AlbumMembership(models.Model):
    class Permissions(models.TextChoices):
        CAN_UPLOAD = 'can_upload'
        CAN_DOWNLOAD = 'can_download'
        CAN_ACCESS_METADATA = 'can_access_metadata'
        CAN_EXPORT = 'can_export'
        CAN_REMOVE = 'can_remove'
        CAN_MANAGE_SETTINGS = 'can_manage_settings'
        CAN_MANAGE_MEMBERS = 'can_manage_members'
        CAN_CREATE_TOKEN = 'can_create_token'  # noqa: S105 (a permission name, not a secret)
        CAN_CREATE_SUBALBUM = 'can_create_subalbum'
        CAN_COPY_DATA = 'can_copy_data'

    PERMISSION_LABELS = {
        'can_upload': _('Upload'),
        'can_download': _('Download'),
        'can_access_metadata': _('Metadata access'),
        'can_export': _('Export CSV / Excel'),
        'can_remove': _('Remove series / study'),
        'can_manage_settings': _('Manage settings'),
        'can_manage_members': _('Manage members'),
        'can_create_token': _('Create API token'),
        'can_create_subalbum': _('Create sub-album'),
        'can_copy_data': _('Copy data to another album'),
    }

    GRANTABLE_PERMISSIONS = tuple(PERMISSION_LABELS)

    IMPLIED_PERMISSIONS = {'can_access_metadata': 'can_download'}
    """Permission → the permission that implies it: whoever downloads the studies reads their metadata. A membership holds a
    permission through its own flag or through the one implying it (``holds``, ``granting``); the flag stays the member's own
    value, which counts again once the implying permission is revoked."""

    album = models.ForeignKey(Album, on_delete=models.CASCADE, related_name='memberships')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True)
    group = models.ForeignKey(Group, on_delete=models.CASCADE, null=True, blank=True)

    can_upload = models.BooleanField(default=False)
    can_download = models.BooleanField(default=False)
    # Read the DICOM metadata of the album's studies without their pixel data: what a metadata DICOMweb token reads (QIDO-RS,
    # the WADO-RS .../metadata resources). Implied by can_download.
    can_access_metadata = models.BooleanField(default=False)
    can_export = models.BooleanField(default=False)
    can_remove = models.BooleanField(default=False)
    # Edit the details of the album on its settings page (name, description, keywords, category, licence, reference,
    # contact), without managing its members (can_manage_members) nor its stewards (administrators only).
    can_manage_settings = models.BooleanField(default=False)
    can_manage_members = models.BooleanField(default=False)
    can_create_token = models.BooleanField(default=False)
    can_create_subalbum = models.BooleanField(default=False)
    can_copy_data = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(Q(user__isnull=False, group__isnull=True) | Q(user__isnull=True, group__isnull=False)),
                name='album_membership_has_user_or_group',
            ),
            models.UniqueConstraint(
                fields=['album', 'user'],
                condition=Q(user__isnull=False),
                name='unique_album_user_membership',
            ),
            models.UniqueConstraint(
                fields=['album', 'group'],
                condition=Q(group__isnull=False),
                name='unique_album_group_membership',
            ),
        ]

    def __str__(self) -> str:
        return f'{self.user or self.group} -> {self.album}'

    @property
    def display_name(self) -> str:
        """Plain name of the user or group."""
        return str(self.user or self.group)

    @property
    def is_group(self) -> bool:
        return self.group_id is not None

    @property
    def initials(self) -> str:
        """First two letters of the name, for the avatar."""
        return self.display_name[:2].upper()

    @classmethod
    def granting(cls, permission: str, prefix: str = '') -> Q:
        """The membership rows that grant ``permission``: its own flag, or the permission implying it. ``prefix`` is the path to
        the memberships from the filtered model (``'memberships__'`` from Album)."""
        condition = Q(**{f'{prefix}{permission}': True})
        if implied_by := cls.IMPLIED_PERMISSIONS.get(permission):
            condition |= Q(**{f'{prefix}{implied_by}': True})
        return condition

    def holds(self, permission: str) -> bool:
        """Whether this membership grants ``permission``: its own flag, or the permission implying it."""
        implied_by = self.IMPLIED_PERMISSIONS.get(permission)
        return getattr(self, permission) or (implied_by is not None and getattr(self, implied_by))
