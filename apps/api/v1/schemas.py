"""Pydantic schemas (output) for the REST API v1."""

from datetime import date, datetime
from enum import Enum

from ninja import Field, Schema

from apps.albums.models.album import MAX_DEPTH, Album
from apps.albums.models.album_membership import AlbumMembership
from apps.albums.services.album_duplication import Mode

# The categories a client may choose: Snapshot is given by freezing an album only. Folder is for a new album only (a copy
# or an existing album answers 422).
AlbumCategory = Enum('AlbumCategory', {category: category for category in Album.Category.selectable()}, type=str)
# The curation state of an album, or '' (``unset``) when none is given.
AlbumCurationState = Enum('AlbumCurationState', {'unset': ''} | {state: state for state in Album.CurationState.values}, type=str)

# The permissions a member of an album may be granted.
GrantablePermission = Enum('GrantablePermission', {permission: permission for permission in AlbumMembership.GRANTABLE_PERMISSIONS}, type=str)

# How to duplicate an album: see apps.albums.services.album_duplication.
DuplicationMode = Enum('DuplicationMode', {mode.value: mode.value for mode in Mode}, type=str)

# The series one copy request names at most: page through larger selections.
MAX_COPIED_SERIES = 1000

# ── Albums ────────────────────────────────────────────────────────────────────


class AlbumOut(Schema):
    id: int
    album_id: str
    name: str
    description: str
    public: bool
    category: str
    # The curation level: one of bronze, silver, gold; '' when unset.
    curation_state: str
    project_id: int
    project_name: str
    # The parent album of a sub-album, when the caller sees it.
    parent_album_id: str | None
    # The album's own studies and series, without those a sub-album inherits.
    study_count: int
    series_count: int
    # FEAT-06: the description is restricted Markdown; the other metadata are optional ('' when unset).
    keywords: list[str]
    license: str
    reference: str
    contact_email: str
    # Set on a frozen album (a snapshot made by freezing an album, whose series never change); None otherwise.
    frozen_at: datetime | None
    created_at: datetime
    # The last change of the album's settings.
    updated_at: datetime
    # The last change of the album's series (upload, STOW-RS, copy, removal); None when none since this field exists.
    last_ingestion_at: datetime | None

    @staticmethod
    def resolve_keywords(album) -> list[str]:
        """Prefetched by the views (``keywords``)."""
        return [keyword.name for keyword in album.keywords.all()]


class SubAlbumIn(Schema):
    """A sub-album to create: its name is unique among the sub-albums of its parent."""

    name: str = Field(min_length=1, max_length=255)
    description: str = Field(default='', max_length=2000)
    category: AlbumCategory


class SeriesCopyIn(Schema):
    """Series of the album to copy into another album of its project, by SeriesInstanceUID."""

    # The album_id of the destination album.
    destination: str = Field(min_length=1, max_length=8)
    series: list[str] = Field(min_length=1, max_length=MAX_COPIED_SERIES)


class SeriesCopyOut(Schema):
    """What the copy did with each requested series (SeriesInstanceUIDs, ordered)."""

    source: str
    destination: str
    # Linked to the destination by this call.
    copied: list[str]
    # Held by the destination already: nothing to do.
    already_held: list[str]
    # Held by a parent album of the destination, which therefore already shows them: never linked to it.
    already_shown: list[str]
    # Shown by the source from one of its parent albums, on which the caller does not hold ``can_copy_data``: not copied.
    not_permitted: list[str]


class AlbumDuplicateIn(Schema):
    """How to duplicate an album into a new album of its project, and the name of its copy, unique among the root albums of the project."""

    name: str = Field(min_length=1, max_length=255)
    # ``lineage`` and ``merged`` duplicate a sub-album with what it inherits from its parent albums.
    mode: DuplicationMode = DuplicationMode.album
    # The category of the copy: by default the album's, required for a frozen album (Snapshot is for frozen albums only);
    # never ``folder``, since a copy holds series (422).
    category: AlbumCategory | None = None
    # ``lineage`` only: the ``album_id`` of a parent album → the name of its copy. A parent left out gets "<name> (copy)".
    parent_names: dict[str, str] = Field(default_factory=dict, max_length=MAX_DEPTH)


class AlbumDuplicateOut(Schema):
    """The albums a duplication created."""

    # The copy of the album.
    album: AlbumOut
    # ``lineage``: the copies of its parent albums, root first, ``album`` being a sub-album of the last one. Else empty.
    parents: list[AlbumOut]
    # The links created between the copies and the series, all copies together.
    series_count: int


class AlbumIn(Schema):
    """A root album to create in a project: its name is unique among the root albums of the project. The other details are optional."""

    name: str = Field(min_length=1, max_length=255)
    description: str = Field(default='', max_length=2000)
    category: AlbumCategory
    curation_state: AlbumCurationState = AlbumCurationState.unset
    # 20 at most, 64 characters each; the same keyword whatever its case.
    keywords: list[str] = Field(default_factory=list, max_length=20)
    license: str = Field(default='', max_length=500)
    reference: str = Field(default='', max_length=255)
    contact_email: str = Field(default='', max_length=254)


class AlbumPatchIn(Schema):
    """The details of an album to change: the fields left out are kept. ``keywords`` replaces all of them."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    category: AlbumCategory | None = None
    # '' unsets it.
    curation_state: AlbumCurationState | None = None
    keywords: list[str] | None = Field(default=None, max_length=20)
    license: str | None = Field(default=None, max_length=500)
    reference: str | None = Field(default=None, max_length=255)
    contact_email: str | None = Field(default=None, max_length=254)


# ── Users and members ────────────────────────────────────────────────────────────


class UserOut(Schema):
    id: int
    username: str
    email: str
    full_name: str

    @staticmethod
    def resolve_full_name(user) -> str:
        return user.get_full_name()


class TokenInfoOut(Schema):
    """The token of the call."""

    # 'personal': a personal token; 'application': the access token of an application the user signed in to.
    kind: str
    # The name of the personal token, or of the application.
    name: str
    # The scopes of an access token; None for a personal token, which is not limited by scopes.
    scopes: list[str] | None
    expires_at: datetime


class MeOut(Schema):
    """The user of the token, and the token."""

    id: int
    username: str
    email: str
    first_name: str
    last_name: str
    is_superuser: bool
    token: TokenInfoOut


class MemberOut(Schema):
    """A row of the album's access table: a steward, a member, or a group membership kept from before groups were set aside."""

    # None for a group membership.
    user: UserOut | None
    group: str | None
    # A steward administers the album and holds every permission; only the settings page changes the stewards.
    steward: bool
    # The permissions held on the album (none of can_upload, can_remove on a frozen album or a folder).
    permissions: list[str]


class MemberIn(Schema):
    """A new member of the album: a member of the project, or of the parent album for a sub-album."""

    # The username, or the email address, of the user.
    user: str = Field(min_length=1, max_length=254)
    permissions: list[GrantablePermission] = Field(default_factory=list)


class MemberPermissionsIn(Schema):
    """Permissions of a member to grant and to revoke; the others are kept."""

    grant: list[GrantablePermission] = Field(default_factory=list)
    revoke: list[GrantablePermission] = Field(default_factory=list)


# ── Projects ──────────────────────────────────────────────────────────────────


class ProjectAlbumOut(Schema):
    """An album as listed in its project; ``GET /albums/{album_id}/`` gives the whole of it."""

    album_id: str
    name: str
    public: bool
    category: str
    # The parent album of a sub-album, when the caller sees it.
    parent_album_id: str | None


class ProjectOut(Schema):
    id: int
    name: str
    description: str
    public: bool
    ethics_number: str
    created_at: datetime
    # The last change of the project's settings.
    updated_at: datetime
    # The last change of the series of one of its albums, or the deletion of an album; None when none since this field exists.
    last_activity_at: datetime | None
    albums: list[ProjectAlbumOut]

    @staticmethod
    def resolve_albums(project) -> list:
        """Only the albums of the project the caller sees, loaded by the view into ``visible_albums``."""
        return project.visible_albums


# ── Series ─────────────────────────────────────────────────────────────────────


class SeriesOut(Schema):
    id: int
    orthanc_id: str
    uid: str
    description: str
    modality: str
    study_id: int
    study_uid: str
    study_date: date | None
    # Shown by a sub-album from one of its parent albums, not held by the album itself.
    inherited: bool
    # The instances of the series in Orthanc and the bytes of their DICOM files, as known to Isengard: counted at each upload
    # and checked against Orthanc every night (counters_synced_at). None until a first check.
    instance_count: int | None
    size_bytes: int | None
    counters_synced_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @staticmethod
    def resolve_instance_count(series) -> int | None:
        return series.instance_count if series.counters_synced_at is not None else None

    @staticmethod
    def resolve_size_bytes(series) -> int | None:
        return series.size_bytes if series.counters_synced_at is not None else None


# ── Studies of an album ──────────────────────────────────────────────────────────


class AlbumStudyOut(Schema):
    orthanc_id: str
    uid: str
    patient_id: str
    patient_name: str
    date: date | None
    description: str
    accession_number: str
    # The modalities and number of the study's series the album shows (inherited ones included).
    modalities: list[str]
    series_count: int


class AlbumStudyPageOut(Schema):
    items: list[AlbumStudyOut]
    # The number of studies matching the filters, all pages together.
    count: int


# ── Study search ───────────────────────────────────────────────────────────────


class StudyAlbumOut(Schema):
    """An album the caller sees that holds a series of the study."""

    album_id: str
    name: str
    project_id: int
    project_name: str


class StudyHitOut(Schema):
    orthanc_id: str
    uid: str
    patient_id: str
    patient_name: str
    date: date | None
    description: str
    accession_number: str
    modalities: list[str]
    albums: list[StudyAlbumOut]


class StudySearchOut(Schema):
    items: list[StudyHitOut]
    # More studies match than ``limit``: refine the query.
    has_more: bool


# ── Album tokens ───────────────────────────────────────────────────────────────


class AlbumTokenIn(Schema):
    """A DICOMweb token of the album, with at least one of ``can_read``, ``can_read_metadata`` and ``can_write``."""

    description: str = Field(max_length=255)
    # Every DICOMweb read: QIDO-RS and WADO-RS (whole studies, frames, rendered images). Requires can_download.
    can_read: bool = False
    # The metadata only: QIDO-RS and the three WADO-RS .../metadata resources. Requires can_access_metadata; can_read includes it.
    can_read_metadata: bool = False
    can_write: bool = False
    # For a sub-album: whether the reads also reach the series of its parent albums (those the caller sees), which then
    # requires the read access chosen on each of them too; False limits them to the album's own series. Ignored otherwise.
    reads_parent_albums: bool = True
    # At most settings.TOKEN_MAX_LIFETIME ahead.
    expiration_date: datetime


class AlbumTokenOut(Schema):
    id: int
    description: str
    can_read: bool
    can_read_metadata: bool
    can_write: bool
    # Whether its reads also reach the series of the parent albums; always False for a token of a root album.
    reads_parent_albums: bool
    expiration_date: datetime
    created_at: datetime


class ListedAlbumTokenOut(AlbumTokenOut):
    """A token of the album, as its token page lists it: never its value, which is not stored."""

    # ACTIVE, EXPIRED or REVOKED.
    state: str
    last_used: datetime | None
    created_by: str
    # The application, or the personal token, that created it through the REST API; '' from the web pages.
    issued_via: str
    # The study a token is limited to; None for the whole album.
    study_uid: str | None

    @staticmethod
    def resolve_state(token) -> str:
        return token.state.value

    @staticmethod
    def resolve_created_by(token) -> str:
        return token.created_by.get_username()

    @staticmethod
    def resolve_issued_via(token) -> str:
        return token.issuer

    @staticmethod
    def resolve_study_uid(token) -> str | None:
        return token.study.uid if token.study_id else None


class CreatedAlbumTokenOut(AlbumTokenOut):
    # The raw token, answered once at creation and never stored: use it as ``Authorization: Bearer <token>`` on DICOMweb.
    token: str


# ── Errors ─────────────────────────────────────────────────────────────────────


class ErrorOut(Schema):
    detail: str
