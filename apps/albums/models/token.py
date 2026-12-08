from datetime import timedelta

from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy as _

from apps.core.models.series import Series

# An active token expiring within this delay is flagged on the token lists, so that it is renewed before it stops working.
EXPIRY_WARNING = timedelta(days=7)


def default_expiration_date():
    return timezone.now() + relativedelta(months=1)


def expiration_date_error(expiration_date) -> str | None:
    """Why a token created now cannot expire at ``expiration_date`` (not in the future, or beyond settings.TOKEN_MAX_LIFETIME), or None."""
    if timezone.is_naive(expiration_date):
        expiration_date = timezone.make_aware(expiration_date)
    now = timezone.now()
    if expiration_date <= now:
        return gettext('The expiration date must be in the future.')
    if expiration_date > now + settings.TOKEN_MAX_LIFETIME:
        return gettext('A token can be valid for %(days)d days at most.') % {'days': settings.TOKEN_MAX_LIFETIME.days}
    return None


class BaseTokenQuerySet(models.QuerySet):
    def valid(self) -> 'BaseTokenQuerySet':
        """Tokens that authenticate: neither revoked nor expired (same rule as ``BaseToken.is_valid_token``)."""
        return self.filter(status=BaseToken.Status.ACTIVE, expiration_date__gte=timezone.now())


class BaseToken(models.Model):
    """State shared by the DICOMweb album tokens (``Token``) and the personal API tokens (``UserToken``).

    Only the SHA-256 hex digest of the raw token is stored, in ``hash_token``.
    """

    class Status(models.TextChoices):
        """What is stored. Expiry is never stored: it follows from ``expiration_date`` (see ``State``)."""

        ACTIVE = 'ACTIVE', _('Active')
        REVOKED = 'REVOKED', _('Revoked')

    class State(models.TextChoices):
        """What a token is at a given time, derived from ``status`` and ``expiration_date``."""

        ACTIVE = 'ACTIVE', _('Active')
        EXPIRED = 'EXPIRED', _('Expired')
        REVOKED = 'REVOKED', _('Revoked')

    hash_token = models.CharField(max_length=64, unique=True, editable=False, null=False)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE, null=False)

    created_at = models.DateTimeField(auto_now_add=True, null=False)
    expiration_date = models.DateTimeField(default=default_expiration_date, null=False)
    last_used = models.DateTimeField(null=True, blank=True)

    class Meta:
        abstract = True

    @property
    def is_expired(self) -> bool:
        return timezone.now() > self.expiration_date

    @property
    def expires_soon(self) -> bool:
        """Active, and expiring within ``EXPIRY_WARNING``."""
        return self.state == self.State.ACTIVE and self.expiration_date - timezone.now() <= EXPIRY_WARNING

    @property
    def is_invalid(self) -> bool:
        return self.is_expired or self.status == self.Status.REVOKED

    @property
    def is_valid_token(self) -> bool:
        return not self.is_invalid

    @property
    def state(self) -> 'BaseToken.State':
        if self.status == self.Status.REVOKED:
            return self.State.REVOKED
        return self.State.EXPIRED if self.is_expired else self.State.ACTIVE


class Token(BaseToken):
    """DICOMweb token of an album, created by a user to integrate a tool."""

    description = models.CharField(max_length=255, null=False)

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=False)
    # How a token created through the REST API was created, so that the album's administrators see who holds it; both None
    # when created from the web pages. ``issued_via``: the application that signed ``created_by`` in with Isengard and created
    # it with their access token (e.g. job-manager). ``issued_through``: the personal token of the call, for a script of the
    # user. SET_NULL: deleting the application or the personal token does not delete what it created.
    issued_via = models.ForeignKey(settings.OAUTH2_PROVIDER_APPLICATION_MODEL, on_delete=models.SET_NULL, related_name='issued_album_tokens', null=True, blank=True)
    issued_through = models.ForeignKey('UserToken', on_delete=models.SET_NULL, related_name='issued_tokens', null=True, blank=True)
    album = models.ForeignKey('Album', on_delete=models.CASCADE, related_name='tokens', null=False)
    # When set, the token only reaches this study's series of the album. CASCADE, never SET_NULL: losing the study must not
    # widen the token to the whole album.
    study = models.ForeignKey('core.Study', on_delete=models.CASCADE, related_name='tokens', null=True, blank=True)

    # can_read: every DICOMweb read (QIDO-RS, WADO-RS: whole studies, frames, rendered). can_read_metadata: the metadata only
    # (QIDO-RS and the three WADO-RS .../metadata resources), never pixel data; can_read implies it (``reads_metadata``).
    can_read = models.BooleanField(default=False, null=False)
    can_read_metadata = models.BooleanField(default=False, null=False)
    can_write = models.BooleanField(default=False, null=False)
    # The scope of the reads of a token of a sub-album: True, the series of the album and those of its parent albums its
    # creator sees, as the album page shows them; False, the album's own series only. Set by ``create_album_token``: False
    # for a root album, a sub-album whose parents its creator does not see, and a token that reads nothing (write only).
    reads_parent_albums = models.BooleanField(default=False, null=False)

    objects = BaseTokenQuerySet.as_manager()

    def __str__(self) -> str:
        return self.description

    @property
    def reads_metadata(self) -> bool:
        """Whether the token reads the metadata: with metadata read access, or read access, which includes it."""
        return self.can_read or self.can_read_metadata

    @property
    def metadata_only(self) -> bool:
        """Whether the token reads the metadata and nothing else of the images."""
        return self.can_read_metadata and not self.can_read

    @property
    def issuer(self) -> str:
        """What created the token through the REST API, for the token lists: the application's name, else the personal token's name; '' from the web pages."""
        if self.issued_via_id:
            return self.issued_via.name
        return self.issued_through.name if self.issued_through_id else ''

    async def scoped_series(self, *, write: bool = False) -> models.QuerySet[Series]:
        """The series this token can reach: those its album shows its creator (``access.series_scope``), inherited ones
        included only when it ``reads_parent_albums``, narrowed to its study when it has one. ``album`` and ``created_by``
        must be loaded.

        ``write``: the studies a STOW-RS may store into, whatever ``reads_parent_albums`` says: those the album shows its
        creator, inherited ones included, as before the scope choice. A write reads nothing of them (STOW-RS answers which
        instances it stored) and links the new series to the album itself only; a new instance of an inherited series is
        refused by the ingestion (``Album.aheld_by_ancestors``).

        Computed once per instance and mode, a token being loaded once per request: a viewer sends many requests per study.
        """
        inherited = write or self.reads_parent_albums
        cache = f'_scoped_series_{inherited}'
        if not hasattr(self, cache):
            from apps.albums.services.access import series_scope  # Imported here: access imports the models.

            series = await series_scope(self.created_by, self.album, inherited=inherited)
            setattr(self, cache, series.filter(study_id=self.study_id) if self.study_id else series)
        # A fresh copy each time: callers never share the result cache.
        return getattr(self, cache).all()
