"""Recording when an API or DICOMweb token was last used, without writing to the database on every request."""

import logging
from datetime import timedelta

from django.db.models import Model, Q
from django.utils import timezone

logger = logging.getLogger(__name__)

# last_used is informative only: it is refreshed at most once per interval, so a viewer firing hundreds of requests per study
# costs one UPDATE rather than one per request.
LAST_USED_INTERVAL = timedelta(minutes=5)


async def touch_last_used(token: Model) -> None:
    """Best-effort refresh of ``token.last_used`` when older than LAST_USED_INTERVAL. Errors are logged, never raised."""
    now = timezone.now()
    stale_before = now - LAST_USED_INTERVAL
    if token.last_used is not None and token.last_used > stale_before:
        return
    try:
        # Filtered on the stored value too: of concurrent requests that all read a stale token, only the first writes.
        await type(token).objects.filter(Q(last_used__isnull=True) | Q(last_used__lte=stale_before), pk=token.pk).aupdate(last_used=now)
        token.last_used = now
    except Exception:
        logger.exception('Failed to update last_used for %s pk=%s', type(token).__name__, token.pk)
