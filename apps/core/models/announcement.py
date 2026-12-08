from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class AnnouncementQuerySet(models.QuerySet):
    def current(self, now=None):
        """The announcements to show at ``now``: active, started, not ended."""
        now = now or timezone.now()
        return self.filter(Q(ends_at__isnull=True) | Q(ends_at__gt=now), active=True, starts_at__lte=now)


class Announcement(models.Model):
    """A banner shown to the users (FEAT-04), written by a superuser in the admin: no deployment to tell them something.

    On the projects page (the home page), and under the header of every page when ``everywhere``. The title and body are in
    English, French and German; an empty French or German text falls back to English. The body is restricted Markdown
    (apps.core.templatetags.markdown): links, bold, italics, lists, never raw HTML.
    """

    class Level(models.TextChoices):
        INFO = 'info', _('Information')
        WARNING = 'warning', _('Warning')
        MAINTENANCE = 'maintenance', _('Maintenance')

    LANGUAGES = ('en', 'fr', 'de')

    title_en = models.CharField(_('title (English)'), max_length=200)
    title_fr = models.CharField(_('title (French)'), max_length=200, blank=True)
    title_de = models.CharField(_('title (German)'), max_length=200, blank=True)
    body_en = models.TextField(_('text (English)'), blank=True, help_text=_('Markdown: **bold**, *italics*, [link](https://…), lists. No HTML.'))
    body_fr = models.TextField(_('text (French)'), blank=True)
    body_de = models.TextField(_('text (German)'), blank=True)
    level = models.CharField(_('level'), max_length=16, choices=Level.choices, default=Level.INFO)
    starts_at = models.DateTimeField(_('shown from'), default=timezone.now)
    ends_at = models.DateTimeField(_('shown until'), null=True, blank=True, help_text=_('Empty: until it is deactivated.'))
    everywhere = models.BooleanField(_('on every page'), default=False, help_text=_('Else on the projects page only.'))
    dismissible = models.BooleanField(_('dismissible'), default=True, help_text=_('Each browser remembers that it was closed, until the announcement is edited.'))
    active = models.BooleanField(_('active'), default=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = AnnouncementQuerySet.as_manager()

    class Meta:
        verbose_name = _('Announcement')
        verbose_name_plural = _('Announcements')
        ordering = ('-starts_at', '-pk')
        constraints = [
            models.CheckConstraint(condition=Q(ends_at__isnull=True) | Q(ends_at__gt=models.F('starts_at')), name='announcement_ends_after_it_starts'),
        ]

    def __str__(self) -> str:
        return self.title_en

    def _text(self, field: str, language: str | None) -> str:
        language = (language or 'en').split('-')[0]
        if language in self.LANGUAGES and (value := getattr(self, f'{field}_{language}')):
            return value
        return getattr(self, f'{field}_en')

    def title(self, language: str | None) -> str:
        return self._text('title', language)

    def body(self, language: str | None) -> str:
        return self._text('body', language)

    @property
    def dismiss_key(self) -> str:
        """What a browser remembers once it closed the announcement: an edited announcement shows again."""
        return f'{self.pk}:{int(self.updated_at.timestamp())}'
