"""Series thumbnails (PERF-06, decision D-10 of docs/roadmap-2026-11-analyse-optimisations.md): signed URLs, files on disk,
sent by nginx.

An expanded study shows up to dozens of thumbnails. Each used to cost a request to Django of 5 to 7 SQL queries (the album's
visibility, its series scope, the series), then the cache or Orthanc. Now the page that lists the series of a study, which has
just checked the access, links each thumbnail by a **signed URL** (``thumbnail_url``):
``/thumbnails/<series Orthanc ID>/<version>.jpg?e=<expiry>&s=<signature>``. The signature (HMAC of SECRET_KEY) covers the
series, its version, the expiry and the session key of the browser it was issued to: ``check`` verifies it without any query,
from the session cookie alone, so that a copied link is useless to anyone else, and it expires (``settings.THUMBNAILS
['URL_LIFETIME']``, one hour, rounded up to the next half-hour). A revoked access therefore still sees, that long, the thumbnails
already issued to it, as the DICOMweb frames nginx keeps 5 minutes. No patient data in the URL: an Orthanc ID is a hash.

The JPEG Orthanc rendered is kept in ``settings.THUMBNAILS['DIR']`` under a name made of the series and its version
(``<orthanc_id>-<version>.jpg``), written atomically, and sent by nginx (X-Accel-Redirect to its internal /_thumbnails/), or by
Django when ``VIA_NGINX`` is off. The version is the date of the last instance Isengard stored in the series (else its creation):
a new instance may change the first one, hence the image. A series of a modality without a useful preview (SR, SEG, ...) is shown a
static image, picked in the template from the local modality: no request to Django at all. ``schedule_pregeneration`` renders the
thumbnails of new series after an upload, so that the first look at the study does not wait for Orthanc.
"""

import asyncio
import logging
import math
import os
import re
import tempfile
import time
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.http import HttpRequest
from django.templatetags.static import static
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac

from apps.core.models.series import Series
from apps.core.services import orthanc
from apps.core.services.concurrency import gather_bounded

logger = logging.getLogger(__name__)

# The static images of the series Orthanc is not asked to render (apps/core/static/images/series/).
GENERIC_IMAGES = {modality: f'images/series/dicom_{modality.lower()}_image.png' for modality in orthanc.NOT_RENDERED_MODALITIES}
# A series Orthanc could not render (empty, missing, an instance it cannot decode).
FALLBACK_IMAGE = 'images/series/dicom_generique_image.png'

# Thumbnails rendered at once by a pregeneration: Orthanc reads a whole instance for each.
PREGENERATION_CONCURRENCY = 4
# The expiry of a URL is rounded up to this, so that the page links the same URLs for a while and the browser keeps the images.
EXPIRY_STEP = 1800
# The files written between two prunings of the directory.
PRUNE_EVERY = 100

_SALT = 'apps.albums.services.thumbnails'
# What an Orthanc ID looks like (5 groups of 8 hex digits): checked before it names a file. Lenient enough for the tests' IDs.
_ORTHANC_ID = re.compile(r'[0-9A-Za-z][0-9A-Za-z-]{0,63}')
# The pregenerations in flight: a task the event loop only holds weakly would be collected mid-way.
_TASKS: set[asyncio.Task] = set()
_writes = 0


def version(series: Series) -> int:
    """The version of the series' thumbnail: the date of its last instance stored by Isengard, else of its creation."""
    return _version(series.last_instance_at, series.created_at)


def _version(last_instance_at: datetime | None, created_at: datetime) -> int:
    return int((last_instance_at or created_at).timestamp())


def thumbnail_url(request: HttpRequest, series: Series) -> str:
    """The URL of the thumbnail of ``series`` for the browser of ``request``, whose access to it was just checked.

    A static image for a modality without a useful preview; else the signed URL of the rendered JPEG.
    """
    if series.modality in GENERIC_IMAGES:
        return static(GENERIC_IMAGES[series.modality])
    series_version = version(series)
    expires = expiry()
    signature = _signature(series.orthanc_id, series_version, expires, _session_key(request))
    return f'{reverse("series_thumbnail", args=[series.orthanc_id, series_version])}?e={expires}&s={signature}'


def expiry(now: float | None = None) -> int:
    """When a URL issued at ``now`` expires: URL_LIFETIME later, rounded up to the next EXPIRY_STEP (epoch seconds)."""
    now = time.time() if now is None else now
    return int(math.ceil((now + settings.THUMBNAILS['URL_LIFETIME'].total_seconds()) / EXPIRY_STEP) * EXPIRY_STEP)


def check(request: HttpRequest, orthanc_id: str, series_version: int, expires: str | None, signature: str | None) -> bool:
    """Whether the signed URL is valid for the browser of ``request``: issued to its session, not expired. No query: the session
    key is read from the cookie, never loaded from the database."""
    session_key = _session_key(request)
    if not session_key or not signature or not _ORTHANC_ID.fullmatch(orthanc_id):
        return False
    try:
        expires_at = int(expires or '')
    except ValueError:
        return False
    if expires_at < time.time():
        return False
    return constant_time_compare(signature, _signature(orthanc_id, series_version, expires_at, session_key))


def _session_key(request: HttpRequest) -> str:
    return request.COOKIES.get(settings.SESSION_COOKIE_NAME, '')


def _signature(orthanc_id: str, series_version: int, expires: int, session_key: str) -> str:
    return salted_hmac(_SALT, f'{orthanc_id}:{series_version}:{expires}:{session_key}', algorithm='sha256').hexdigest()


def etag(orthanc_id: str, series_version: int) -> str:
    return f'"{orthanc_id}-{series_version}"'


def file_path(orthanc_id: str, series_version: int) -> Path:
    """Where the thumbnail of this version of the series is kept. ``orthanc_id`` must have passed ``check``."""
    return Path(settings.THUMBNAILS['DIR']) / f'{orthanc_id}-{series_version}.jpg'


async def ensure(orthanc_id: str, series_version: int) -> Path | None:
    """The file of the thumbnail, rendered by Orthanc and written first if missing; None when Orthanc has nothing to preview
    (the generic image is shown). OrthancUnavailable propagates: the page answers 503 for this image only."""
    path = file_path(orthanc_id, series_version)
    if path.exists():
        return path
    content = await orthanc.render_thumbnail(orthanc_id)
    if content is None:
        return None
    await asyncio.to_thread(_write, path, orthanc_id, content)
    return path


def _write(path: Path, orthanc_id: str, content: bytes) -> None:
    """Writes the file atomically (a temporary file renamed over it: nginx never sends half a file), and deletes the older
    versions of the series' thumbnail."""
    global _writes
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix='.tmp-', suffix='.jpg')
    try:
        with os.fdopen(descriptor, 'wb') as file:
            file.write(content)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    older = re.compile(rf'{re.escape(orthanc_id)}-\d+\.jpg')
    for other in path.parent.glob(f'{orthanc_id}-*.jpg'):
        if other != path and older.fullmatch(other.name):
            other.unlink(missing_ok=True)
    _writes += 1
    if _writes % PRUNE_EVERY == 0:
        prune(path.parent)


def prune(directory: Path, max_files: int | None = None) -> int:
    """Deletes the oldest thumbnails past ``max_files`` (settings.THUMBNAILS['MAX_FILES']), down to 90 % of it; returns how many."""
    max_files = settings.THUMBNAILS['MAX_FILES'] if max_files is None else max_files
    files = [entry for entry in os.scandir(directory) if entry.name.endswith('.jpg') and not entry.name.startswith('.')]
    if len(files) <= max_files:
        return 0
    files.sort(key=lambda entry: entry.stat().st_mtime)
    excess = files[: len(files) - int(max_files * 0.9)]
    for entry in excess:
        Path(entry.path).unlink(missing_ok=True)
    return len(excess)


async def schedule_pregeneration(series_orthanc_ids: Iterable[str]) -> None:
    """Renders, in the background, the thumbnails of ``series_orthanc_ids`` not on disk yet: call it once an upload or a STOW-RS
    request has stored its instances, so that the first look at the study does not wait for Orthanc.

    Awaits one query (the versions of the series, read while the request still holds its database connection), then returns:
    the rendering runs as a task of the event loop, PREGENERATION_CONCURRENCY at a time, after the response. A failure is logged,
    never raised; a series of a modality without a preview, or whose thumbnail exists, is skipped.
    """
    orthanc_ids = sorted(set(series_orthanc_ids))
    if not orthanc_ids or not settings.THUMBNAILS.get('PREGENERATE', True):
        return
    rows = Series.objects.filter(orthanc_id__in=orthanc_ids).exclude(modality__in=list(GENERIC_IMAGES)).values_list('orthanc_id', 'last_instance_at', 'created_at')
    missing = [(orthanc_id, _version(last, created)) async for orthanc_id, last, created in rows]
    missing = [item for item in missing if not file_path(*item).exists()]
    if not missing:
        return
    task = asyncio.create_task(_pregenerate(missing))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def _pregenerate(items: list[tuple[str, int]]) -> int:
    results = await gather_bounded(_render_quietly, items, limit=PREGENERATION_CONCURRENCY)
    rendered = sum(results)
    logger.info('Pregenerated %d of %d series thumbnails', rendered, len(items))
    return rendered


async def _render_quietly(item: tuple[str, int]) -> bool:
    orthanc_id, series_version = item
    try:
        return await ensure(orthanc_id, series_version) is not None
    except Exception as exc:  # A thumbnail that fails now is rendered when first shown: nothing to fail here.
        logger.warning('Could not pregenerate the thumbnail of series %s: %s', orthanc_id, exc)
        return False
