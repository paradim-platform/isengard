import re
import secrets
import string
from collections.abc import Iterable

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import ManyToManyField, Q
from django.utils.translation import gettext_lazy as _

from apps.core.models.series import Series

from .project import Project

# The materialized path of an album (DB-05): the ids of its ancestors, root first, each on PATH_SEGMENT_WIDTH digits and
# followed by PATH_SEPARATOR. A root album has an empty path; the child of album 7 has '0000000007.', its own child
# '0000000007.0000000013.'. The parent is set at creation and never changed, so the path never changes either.
PATH_SEGMENT_WIDTH = 10
PATH_SEPARATOR = '.'
PATH_MAX_LENGTH = 255
# Ancestors an album may have: as many segments as the path holds (the pages indent five levels).
MAX_DEPTH = PATH_MAX_LENGTH // (PATH_SEGMENT_WIDTH + len(PATH_SEPARATOR))


def path_segment(album_pk: int) -> str:
    """The segment of the album ``album_pk`` in the path of its sub-albums."""
    return f'{album_pk:0{PATH_SEGMENT_WIDTH}d}{PATH_SEPARATOR}'


def path_ids(path: str) -> list[int]:
    """The ids of the ancestors ``path`` names, root first."""
    return [int(segment) for segment in path.split(PATH_SEPARATOR) if segment]


class AlbumQuerySet(models.QuerySet):
    def visible_to(self, user):
        """Albums visible to the user: public, stewarded by them (the album or its project), or granted to them or their groups.

        Seeing a sub-album gives no access to its parent, nor the reverse: each album is checked on its own.
        """
        if user.is_superuser:
            return self
        if not user.is_authenticated:
            return self.filter(public=True)

        user_groups = user.groups.all()

        return self.filter(Q(public=True) | Q(stewards=user) | Q(project__stewards=user) | Q(memberships__user=user) | Q(memberships__group__in=user_groups)).distinct()

    def siblings(self, project_id: int, parent_id: int | None):
        """The albums among which a name is unique: the sub-albums of ``parent_id``, or the root albums of the project."""
        if parent_id is None:
            return self.filter(project_id=project_id, parent__isnull=True)
        return self.filter(parent_id=parent_id)


class Album(models.Model):
    class Category(models.TextChoices):
        ACQUISITION = 'acquisition', _('Acquisition')
        ALGO = 'algorithm', _('Algorithm')
        HUMAN = 'human', _('Human')
        # An album that holds no series of its own and groups its sub-albums: no one adds series to it
        # (access.LOCKED_DENIED). Chosen at creation, never changed afterwards.
        FOLDER = 'folder', _('Folder')
        # The category of a frozen album, given by the freeze workflow only (apps.albums.services.freeze): no form offers
        # it. The same word in every language, hence no translation.
        SNAPSHOT = 'snapshot', 'Snapshot'

        @classmethod
        def selectable(cls) -> list[str]:
            """The categories a user may choose for a new album: every one but Snapshot."""
            return [category for category in cls.values if category != cls.SNAPSHOT]

        @classmethod
        def with_series(cls) -> list[str]:
            """The categories of a live album that holds series (an existing album, a copy): every one but Snapshot and Folder."""
            return [category for category in cls.values if category not in (cls.SNAPSHOT, cls.FOLDER)]

    class CurationState(models.TextChoices):
        """How far the data of the album has been curated, as a medal: one level at a time, from the rawest to the most
        checked. Shown in its color (partials/curation_badge.html, curation_swatch.html, .curation-* in styles.css)."""

        BRONZE = 'bronze', _('Bronze')
        SILVER = 'silver', _('Silver')
        GOLD = 'gold', _('Gold')

    name = models.CharField(max_length=255)
    album_id = models.CharField(max_length=8, unique=True, editable=False)
    # Restricted Markdown (links, bold, italics, lists: apps.core.templatetags.markdown), 2,000 characters as a project's.
    description = models.CharField(max_length=2000, blank=True)
    # The metadata of a dataset (FEAT-06), all optional.
    keywords = ManyToManyField('Keyword', blank=True, related_name='albums')
    license = models.CharField(max_length=500, blank=True, help_text=_('The licence or the data use agreement of the album, or a link to it.'))
    reference = models.CharField(max_length=255, blank=True, help_text=_('A DOI, an article or a protocol that describes the album.'))
    contact_email = models.EmailField(blank=True, help_text=_('Whom to ask about the data of the album.'))
    # One level of CurationState, or '' when nobody has said: an album created before this field, or left unset.
    # Named "Curation level" in the interface; the field keeps its name, which the REST API shows.
    curation_state = models.CharField(
        max_length=32,
        choices=CurationState.choices,
        blank=True,
        default='',
        verbose_name=_('Curation level'),
        help_text=_('Bronze: the data as received. Silver: cleaned and checked. Gold: curated and validated, ready to use.'),
    )

    public = models.BooleanField(default=False)

    parent = models.ForeignKey('Album', on_delete=models.CASCADE, null=True, blank=True)
    # The ids of the ancestors, root first (see PATH_SEPARATOR): '' for a root album. Set by ``save()`` at creation, from the
    # parent's; never changed. A prefix query (``path__startswith``) finds every sub-album at any depth; the index also has
    # a pattern-ops twin on PostgreSQL for those LIKE 'prefix%' queries.
    path = models.CharField(max_length=PATH_MAX_LENGTH, blank=True, default='', db_index=True, editable=False)
    category = models.CharField(max_length=255, choices=Category.choices)

    series = ManyToManyField(Series)

    stewards = ManyToManyField(settings.AUTH_USER_MODEL, related_name='stewarded_albums')

    # Set once, when the album is created by freezing another one (apps.albums.services.freeze): from then on no one may add
    # or remove its series through the application (access.LOCKED_DENIED). None for a live album.
    frozen_at = models.DateTimeField(null=True, blank=True, editable=False)

    created_at = models.DateTimeField(auto_now_add=True)
    # The last change of the album's settings (name, description, visibility...): ``save()`` only.
    updated_at = models.DateTimeField(auto_now=True)
    # The last change of the album's series (upload, STOW-RS, copy, removal, freeze), set by apps.albums.services.activity
    # (DB-03): the series are a many-to-many, whose writes never touch ``updated_at``. None for an album never written to since.
    last_ingestion_at = models.DateTimeField(null=True, blank=True, editable=False)

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='albums')

    objects = AlbumQuerySet.as_manager()

    class Meta:
        verbose_name = _('Album')
        verbose_name_plural = _('Albums')
        constraints = [
            # A name is unique among siblings: the root albums of a project, or the sub-albums of one album. Two sub-albums of
            # different albums may share a name; a sub-album may also be named like a root album.
            models.UniqueConstraint(fields=['project', 'name'], condition=Q(parent__isnull=True), name='unique_root_album_name_per_project'),
            models.UniqueConstraint(fields=['parent', 'name'], condition=Q(parent__isnull=False), name='unique_sub_album_name_per_parent'),
            # A root album, and only a root album, has an empty path: a sub-album written without ``save()`` (bulk_create, raw SQL)
            # is refused instead of passing for a root.
            models.CheckConstraint(condition=Q(parent__isnull=True, path='') | (Q(parent__isnull=False) & ~Q(path='')), name='album_path_iff_sub_album'),
        ]

    def __str__(self) -> str:
        return self.name

    def __eq__(self, other) -> bool:
        if not isinstance(other, Album):
            return False
        return self.album_id == other.album_id

    def __hash__(self):
        return hash(self.album_id)

    def save(self, *args, **kwargs):
        if not self.album_id:
            self.album_id = self._generate_album_id()
        if self._state.adding and self.parent_id is not None and not self.path:
            # The parent's path, then the parent: known before the insert, written with it.
            self.path = self.parent.path + path_segment(self.parent_id)
            if len(self.path) > PATH_MAX_LENGTH:
                raise ValueError(f'An album has {MAX_DEPTH} levels of parent albums at most.')
        super().save(*args, **kwargs)

    def clean(self):
        """A sub-album stays in its parent's project, and is never more public than its parent. Snapshot is the category of
        the frozen albums only. Folder is chosen at creation, then never gained nor lost (an album holding series would
        become a folder whose series no one can remove): the rule of the forms, for the Django admin too.

        Non-field errors: ``AlbumForm`` has neither ``parent`` nor ``public``, and a ModelForm refuses errors keyed on a field it lacks.
        """
        super().clean()
        if self.parent_id is not None:
            if self.parent.project_id != self.project_id:
                raise ValidationError(_('A sub-album must belong to the project of its parent album.'))
            if self.public and not self.parent.public:
                raise ValidationError(_('A sub-album can only be public if its parent album is public.'))
        if (self.category == Album.Category.SNAPSHOT) != self.is_frozen:
            raise ValidationError(_('Only a frozen album, and every frozen album, has the Snapshot category.'))
        stored = Album.objects.filter(pk=self.pk).values_list('category', flat=True).first() if self.pk else None
        if stored is not None and (stored == Album.Category.FOLDER) != self.is_folder:
            raise ValidationError(_('The Folder category is chosen when the album is created: a folder stays a folder, and an album never becomes one.'))
        if self.pk and not self.public and Album.objects.filter(parent=self, public=True).exists():
            raise ValidationError(_('Make the public sub-albums of this album private first.'))
        if self._state.adding and self.parent_id is not None and self.parent.depth + 1 > MAX_DEPTH:
            raise ValidationError(_('An album cannot have more than %(count)d levels of parent albums.') % {'count': MAX_DEPTH})

    @property
    def reference_url(self) -> str:
        """A link for ``reference``: itself when it is an http(s) URL, the doi.org resolver of a DOI, else ''."""
        reference = self.reference.strip()
        if reference.lower().startswith(('https://', 'http://')):
            return reference
        doi = re.sub(r'^(doi:\s*|https?://(dx\.)?doi\.org/)', '', reference, flags=re.IGNORECASE)
        return f'https://doi.org/{doi}' if re.match(r'^10\.\d{4,9}/\S+$', doi) else ''

    @property
    def depth(self) -> int:
        """The number of ancestors: 0 for a root album."""
        return self.path.count(PATH_SEPARATOR)

    @property
    def ancestor_ids(self) -> list[int]:
        """Ids of the ancestors, nearest first. No query: read from ``path``."""
        return path_ids(self.path)[::-1]

    @property
    def lineage_ids(self) -> list[int]:
        """Ids of this album and of its ancestors, nearest first: the albums whose series this album shows.

        A sub-album extends its parent: it shows its own series and, read-only, those of its ancestors
        (see ``apps.albums.services.access.series_scope``). No query: read from ``path``.
        """
        return [self.pk, *self.ancestor_ids]

    @property
    def subtree_prefix(self) -> str:
        """The start of the path of every sub-album of this album, at any depth."""
        return self.path + path_segment(self.pk)

    @property
    def last_update(self):
        """The last change of the album, of its settings or of its series: the "Last update" of the pages."""
        return max(filter(None, (self.updated_at, self.last_ingestion_at)), default=None)

    @property
    def is_frozen(self) -> bool:
        """A snapshot made by freezing an album: its series never change."""
        return self.frozen_at is not None

    @property
    def is_folder(self) -> bool:
        """An album of the Folder category: it holds no series of its own, only sub-albums."""
        return self.category == Album.Category.FOLDER

    @property
    def series_locked(self) -> bool:
        """No one adds or removes the series of this album: a frozen album or a folder (``access.LOCKED_DENIED``)."""
        return self.is_frozen or self.is_folder

    async def aheld_by_ancestors(self, series_ids: Iterable[int]) -> set[int]:
        """Ids, among ``series_ids``, of the series a parent album (at any level) holds: the series this album already shows.

        Such a series is never linked to this album, which only holds its own results: neither by an upload nor by a copy.
        """
        if not self.parent_id:
            return set()
        held = Album.series.through.objects.filter(album_id__in=self.ancestor_ids, series_id__in=list(series_ids)).values_list('series_id', flat=True)
        return {pk async for pk in held}

    def descendant_ids(self) -> list[int]:
        """Ids of every sub-album, at any depth. One query, on the index of ``path``."""
        return list(Album.objects.filter(path__startswith=self.subtree_prefix).values_list('pk', flat=True))

    async def adescendant_ids(self) -> list[int]:
        """``descendant_ids``, from async code."""
        return [pk async for pk in Album.objects.filter(path__startswith=self.subtree_prefix).values_list('pk', flat=True)]

    def _generate_album_id(self):
        """Generate a unique 8-character album ID."""
        while True:
            album_id = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8))

            if not Album.objects.filter(album_id=album_id).exists():
                return album_id
