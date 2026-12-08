"""The announcements shown to the users (FEAT-04): read once a minute at most, from the shared cache.

Every page renders the banner: the pending announcements (active and not ended, future ones included, so that one starts
on time) are kept ``CACHE_SECONDS`` in the 'shared' cache, common to every worker and pod, and dropped as soon as an
announcement is saved or deleted (``forget``, connected in ``CoreConfig.ready``). The period is checked at each page.
"""

from django.core.cache import caches
from django.db.models import Q
from django.http import HttpRequest
from django.utils import timezone

from apps.core.models.announcement import Announcement

SHARED_CACHE = 'shared'
CACHE_KEY = 'announcements:pending'
CACHE_SECONDS = 60
# The page that shows every announcement; the others only show those meant for every page.
HOME_URL_NAME = 'list_projects'


def pending() -> list[Announcement]:
    """The active announcements that have not ended, the next ones included."""
    cache = caches[SHARED_CACHE]
    announcements = cache.get(CACHE_KEY)
    if announcements is None:
        now = timezone.now()
        announcements = list(Announcement.objects.filter(Q(ends_at__isnull=True) | Q(ends_at__gt=now), active=True))
        cache.set(CACHE_KEY, announcements, CACHE_SECONDS)
    return announcements


def shown_on(request: HttpRequest) -> list[Announcement]:
    """The announcements of the page of ``request``: every current one on the home page, those meant for every page elsewhere."""
    now = timezone.now()
    on_home = getattr(request.resolver_match, 'url_name', None) == HOME_URL_NAME
    return [
        announcement
        for announcement in pending()
        if announcement.starts_at <= now and (announcement.ends_at is None or announcement.ends_at > now) and (on_home or announcement.everywhere)
    ]


def forget(**kwargs) -> None:
    """An announcement changed: the next page reads them again."""
    caches[SHARED_CACHE].delete(CACHE_KEY)
