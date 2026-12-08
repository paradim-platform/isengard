"""The single way Isengard talks to Orthanc: one async HTTP client per worker, explicit timeouts and typed errors.

Views, DICOMweb and services only call the functions of this module; none of them imports pyorthanc or httpx to reach
Orthanc. Every failure is raised as an ``OrthancError``:

- ``OrthancUnavailable`` (→ 503): Orthanc cannot be reached, times out, answers 502/503/504, or its storage or database fails;
- ``OrthancNotFound``    (→ 404): Orthanc does not know the resource;
- ``OrthancRejected``    (→ 502): Orthanc answered with any other error (a malformed instance, a server error…).

The URL, credentials, TLS verification and timeouts are all read from ``settings.ORTHANC`` here, and nowhere else.
"""

import asyncio
import base64
import logging
import os
import re
import ssl
import time
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import contextmanager
from typing import BinaryIO
from urllib.parse import urlsplit

import httpx
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.signals import setting_changed
from django.dispatch import receiver

from apps.core.services.concurrency import gather_bounded

logger = logging.getLogger(__name__)

# Modalities whose first instance makes a poor preview: the pages show an image of their own instead (apps.albums.services.
# thumbnails.GENERIC_IMAGES), and render_thumbnail does not render them. An SR, a PR (presentation state), a KO (key object
# selection), an RTSTRUCT, an RTPLAN, an RTRECORD (treatment record), a REG (registration), a FID (fiducials), an RWV (real world
# value mapping), a DOC (encapsulated PDF), an M3D (3D model) or an ECG (waveform) has no pixels to render; a SEG's first frame is
# a lone mask, an RTDOSE's a dose grid without the anatomy it lies on, an NM's or a PT's a single noisy frame or slice, often from
# the edge of the field, and an SM's (whole slide) a tile or the label of the slide, at full resolution, heavy to read.
NOT_RENDERED_MODALITIES = frozenset({'SR', 'SEG', 'PR', 'KO', 'RTDOSE', 'RTSTRUCT', 'RTPLAN', 'RTRECORD', 'REG', 'FID', 'RWV', 'DOC', 'M3D', 'ECG', 'NM', 'PT', 'SM'})

# Metadata calls, rendered images, single files and the listings of every study or series answer in milliseconds to seconds on
# a small Orthanc, but a very large one can take minutes (GET /studies/{id}/series reads the metadata of every instance of each
# series): a wide read window, the connection itself still failing fast, so that an Orthanc that is down still answers 503
# within seconds. Archives and uploads move whole series: a longer read/write window.
METADATA_TIMEOUT = httpx.Timeout(120.0, connect=3.0)
CONTENT_TIMEOUT = httpx.Timeout(120.0, connect=3.0)
TRANSFER_TIMEOUT = httpx.Timeout(300.0, connect=3.0)

# The box a series thumbnail fits in, in pixels: the album page shows it 120 to 240 CSS pixels wide.
THUMBNAIL_SIZE = 256

# The StudyInstanceUIDs of one POST /tools/find (studies_tags): a list match on Orthanc's index, a few kilobytes of JSON.
STUDY_FIND_BATCH = 100
# What studies_tags sends Orthanc as a UID: in a find, a backslash separates the values of a list, and * or ? are wildcards.
_PLAIN_UID = re.compile(r'[0-9.]+')

SERIES_INSTANCES_TTL = 30.0
_SERIES_INSTANCES_MAX_ENTRIES = 256

_ARCHIVE_CHUNK_SIZE = 64 * 1024
_FILE_CHUNK_SIZE = 1024 * 1024


class OrthancError(Exception):
    """Base class of every Orthanc failure; ``status_code`` is the HTTP status Isengard answers with."""

    status_code = 502


class OrthancUnavailable(OrthancError):
    """Orthanc cannot be reached, timed out, or reported itself unavailable."""

    status_code = 503


class OrthancNotFound(OrthancError):
    """Orthanc does not know the requested resource."""

    status_code = 404


class OrthancRejected(OrthancError):
    """Orthanc refused or failed the request."""

    status_code = 502


_client: httpx.AsyncClient | None = None
_client_loop: asyncio.AbstractEventLoop | None = None
_series_instances_cache: dict[str, tuple[float, list[dict]]] = {}
_now = time.monotonic


def _verify_option() -> ssl.SSLContext | bool:
    """TLS verification of the Orthanc connection: on by default, a CA bundle for a private PKI, off only on purpose."""
    config = settings.ORTHANC
    ca_bundle = config.get('CA_BUNDLE_PATH')
    if ca_bundle:
        return ssl.create_default_context(cafile=ca_bundle)
    if config.get('VERIFY_SSL', True):
        return True
    logger.warning('TLS verification of the Orthanc connection is disabled: only acceptable in local development.')
    return False


def _url_and_auth() -> tuple[str, tuple[str, str] | None]:
    """Orthanc's URL, without its trailing slash, and the (username, password) to reach it with, if any."""
    config = settings.ORTHANC
    url = config.get('ORTHANC_URL', '').rstrip('/')
    if not url:
        raise ImproperlyConfigured("settings.ORTHANC['ORTHANC_URL'] is not set.")
    username = config.get('ORTHANC_USERNAME')
    password = config.get('ORTHANC_PASSWORD')
    return url, (username, password) if username and password else None


def _client_options() -> dict:
    """Everything the Orthanc connection is configured with: URL, credentials, TLS and the default timeout."""
    url, auth = _url_and_auth()
    return {
        'base_url': url,
        'auth': auth,
        'verify': _verify_option(),
        'timeout': METADATA_TIMEOUT,
    }


def _new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(**_client_options())


def _get_client() -> httpx.AsyncClient:
    """The worker's client, created on first use.

    An httpx client is bound to the event loop it first ran in. Under Uvicorn a worker has a single loop for its whole
    life, hence a single client; the sync test client and ``runserver`` run every request in a fresh loop, where the
    client of a loop that is gone is dropped (its connections died with that loop) and a new one is created.
    """
    global _client, _client_loop
    loop = asyncio.get_running_loop()
    if _client is None or _client.is_closed or _client_loop is not loop:
        _client, _client_loop = _new_client(), loop
    return _client


async def aclose() -> None:
    """Close the worker's client: called at ASGI lifespan shutdown."""
    global _client, _client_loop
    client, _client, _client_loop = _client, None, None
    if client is not None and not client.is_closed:
        await client.aclose()


def _reset() -> None:
    """Forget the client and the cache, without awaiting: the next call rebuilds the client from the current settings."""
    global _client, _client_loop
    _client = _client_loop = None
    _series_instances_cache.clear()


@receiver(setting_changed)
def _on_setting_changed(setting, **kwargs) -> None:
    if setting == 'ORTHANC':
        _reset()


# Orthanc's error codes (OrthancStatus in its error body) for a failure of its own storage area or database, which it
# answers with a 500: the database (Database, DatabasePlugin), the storage (CannotWriteFile, FullStorage) and the
# storage plugin (StorageAreaPlugin, an object storage bucket over quota, e.g.). Not the request's fault.
_STORAGE_FAILURES = {11, 14, 19, 31, 32}


def _raise_for_status(response: httpx.Response, what: str) -> None:
    """Raise the OrthancError of a failed response, whose body must have been read for a storage failure to be recognized."""
    if response.is_success:
        return
    if response.status_code == 404:
        raise OrthancNotFound(f'{what}: not found in Orthanc')
    if response.status_code in (502, 503, 504):
        raise OrthancUnavailable(f'{what}: Orthanc answered {response.status_code}')
    if response.status_code == 500 and (orthanc_status := _orthanc_status(response)) in _STORAGE_FAILURES:
        raise OrthancUnavailable(f'{what}: Orthanc answered 500, its storage or database failed (OrthancStatus {orthanc_status})')
    raise OrthancRejected(f'{what}: Orthanc answered {response.status_code}')


def _orthanc_status(response: httpx.Response) -> int | None:
    """The OrthancStatus of Orthanc's error body, or None when the body is not one."""
    try:
        body = response.json()
    except (httpx.ResponseNotRead, ValueError):
        return None
    return body.get('OrthancStatus') if isinstance(body, dict) else None


@contextmanager
def _unavailable_on_transport_error(what: str) -> Iterator[None]:
    try:
        yield
    except httpx.TimeoutException as exc:
        raise OrthancUnavailable(f'{what}: Orthanc timed out') from exc
    except httpx.RequestError as exc:
        raise OrthancUnavailable(f'{what}: Orthanc unreachable ({type(exc).__name__})') from exc


async def _request(method: str, path: str, *, timeout: httpx.Timeout = METADATA_TIMEOUT, **kwargs) -> httpx.Response:
    with _unavailable_on_transport_error(f'{method} {path}'):
        response = await _get_client().request(method, path, timeout=timeout, **kwargs)
    _raise_for_status(response, f'{method} {path}')
    return response


async def _json(method: str, path: str, **kwargs):
    return (await _request(method, path, **kwargs)).json()


# ---------------------------------------------------------------------------
# System
# ---------------------------------------------------------------------------


async def ping(timeout: float = 2.0) -> dict:
    """GET /system with a short timeout, for the health check."""
    return await _json('GET', '/system', timeout=httpx.Timeout(timeout))


# ---------------------------------------------------------------------------
# Studies and series
# ---------------------------------------------------------------------------


async def study_tags(study_orthanc_id: str) -> dict:
    """GET /studies/{id}: MainDicomTags + PatientMainDicomTags (stored by Orthanc at the patient level) + Series."""
    return await _json('GET', f'/studies/{study_orthanc_id}')


async def studies_tags(studies: Sequence[tuple[str, str]]) -> dict[str, dict]:
    """``study_tags`` of many studies, given as (Orthanc ID, StudyInstanceUID) pairs: by Orthanc ID, those Orthanc returns.

    POST /tools/find on a list of StudyInstanceUIDs, expanded (the same answer as GET /studies/{id}), STUDY_FIND_BATCH UIDs a
    call, a few calls at once (``gather_bounded``). Only the Orthanc IDs asked for are kept: Orthanc tells studies apart by their
    PatientID too, so the study of another patient can share the UID. A study is missing from the answer when Orthanc no longer
    has it, when Orthanc cut the find short (its LimitFindResults option), or when its UID is not a plain one: the caller reads
    those one by one with ``study_tags``.
    """
    asked = [(orthanc_id, uid) for orthanc_id, uid in studies if _PLAIN_UID.fullmatch(uid)]
    batches = [asked[start : start + STUDY_FIND_BATCH] for start in range(0, len(asked), STUDY_FIND_BATCH)]

    async def find(batch: list[tuple[str, str]]) -> list[dict]:
        uids = '\\'.join(dict.fromkeys(uid for _, uid in batch))
        return await _json('POST', '/tools/find', json={'Level': 'Study', 'Expand': True, 'Query': {'StudyInstanceUID': uids}})

    asked_ids = {orthanc_id for orthanc_id, _ in asked}
    return {row['ID']: row for rows in await gather_bounded(find, batches) for row in rows if row['ID'] in asked_ids}


async def series_of_study(study_orthanc_id: str) -> list[dict]:
    """GET /studies/{id}/series: detailed list (ID, MainDicomTags, Instances)."""
    return await _json('GET', f'/studies/{study_orthanc_id}/series')


async def all_study_ids() -> list[str]:
    """GET /studies: the Orthanc ID of every study Orthanc holds, those Isengard does not manage included."""
    return await _json('GET', '/studies', timeout=CONTENT_TIMEOUT)


async def all_series_ids() -> list[str]:
    """GET /series: the Orthanc ID of every series Orthanc holds, those Isengard does not manage included."""
    return await _json('GET', '/series', timeout=CONTENT_TIMEOUT)


async def series_statistics(series_orthanc_id: str) -> dict:
    """GET /series/{id}/statistics: CountInstances, and the sizes (in bytes, as strings) of its files: DicomDiskSize, DiskSize..."""
    return await _json('GET', f'/series/{series_orthanc_id}/statistics')


async def series_instances(series_orthanc_id: str, fresh: bool = False) -> list[dict]:
    """GET /series/{id}/instances: detailed list (ID, MainDicomTags), cached for SERIES_INSTANCES_TTL seconds.

    A viewer asks for every frame of a series in turn: each request resolves its instance among those of the series, which
    would otherwise list the series again every time. Storing or deleting an instance through this worker drops the
    cache; ``fresh`` skips it, for a change made through another worker.
    """
    now = _now()
    cached = _series_instances_cache.get(series_orthanc_id)
    if not fresh and cached is not None and now - cached[0] < SERIES_INSTANCES_TTL:
        return cached[1]
    instances = await _json('GET', f'/series/{series_orthanc_id}/instances')
    if len(_series_instances_cache) >= _SERIES_INSTANCES_MAX_ENTRIES:
        _series_instances_cache.clear()
    _series_instances_cache[series_orthanc_id] = (now, instances)
    return instances


async def find_instance_in_series(series_orthanc_id: str, instance_uid: str) -> str | None:
    """The Orthanc ID of the instance with this SOPInstanceUID in the given series, or None.

    Only the instances of that series are looked at: an instance of any other series, another album's included,
    is never resolved (#86, SEC-6). A miss lists the series again, the cached list possibly predating the instance.
    """
    for fresh in (False, True):
        for instance in await series_instances(series_orthanc_id, fresh=fresh):
            if instance.get('MainDicomTags', {}).get('SOPInstanceUID') == instance_uid:
                return instance['ID']
    return None


async def series_has_instance(series_orthanc_id: str, instance_orthanc_id: str) -> bool:
    """Whether the instance with this Orthanc ID belongs to the given series.

    Like ``find_instance_in_series``, an instance of any other series is never accepted; a miss lists the series again.
    """
    for fresh in (False, True):
        if any(instance.get('ID') == instance_orthanc_id for instance in await series_instances(series_orthanc_id, fresh=fresh)):
            return True
    return False


async def is_only_series_with_uid(series_orthanc_id: str, series_uid: str) -> bool:
    """Whether this series is the only one Orthanc holds with this SeriesInstanceUID (POST /tools/lookup).

    Orthanc tells apart two series with the same UID by their PatientID (or StudyInstanceUID): a lookup by UIDs, like the
    DICOMweb plugin's, could then reach an instance of the other one.
    """
    matches = await _json('POST', '/tools/lookup', content=series_uid)
    return [m['ID'] for m in matches if m.get('Type') == 'Series'] == [series_orthanc_id]


async def render_thumbnail(series_orthanc_id: str, quality: int = 30) -> bytes | None:
    """A JPEG preview of the series: its first instance, at most THUMBNAIL_SIZE pixels a side.

    None when the series has nothing to preview (a modality of NOT_RENDERED_MODALITIES, an empty or missing series, an instance
    Orthanc cannot render): the pages show a generic image instead. Rendering one means Orthanc reads the whole instance from its
    storage: the caller keeps the result on disk (apps.albums.services.thumbnails). An Orthanc outage is raised, as OrthancUnavailable.
    """
    try:
        series = await _json('GET', f'/series/{series_orthanc_id}')
        if series.get('MainDicomTags', {}).get('Modality') in NOT_RENDERED_MODALITIES or not series.get('Instances'):
            return None
        # Not /preview, which renders the whole frame (thousands of pixels a side for a mammogram or a slide): the same JPEG,
        # fitted in the box, a fraction of the bytes.
        response = await _request(
            'GET',
            f'/instances/{series["Instances"][0]}/rendered',
            params={'quality': quality, 'width': THUMBNAIL_SIZE, 'height': THUMBNAIL_SIZE},
            headers={'Accept': 'image/jpeg'},
            timeout=CONTENT_TIMEOUT,
        )
    except (OrthancNotFound, OrthancRejected):
        logger.warning('No thumbnail for series %s', series_orthanc_id)
        return None
    return response.content


async def stream_archive(series_orthanc_ids: list[str]) -> AsyncIterator[bytes]:
    """Stream the ZIP archive Orthanc builds for these series (POST /tools/create-archive), chunk by chunk.

    Nothing is written to disk nor held in memory. The request is sent when the iterator is first pulled, so its
    errors surface then: pull the first chunk before committing to a response status.
    """
    what = 'POST /tools/create-archive'
    with _unavailable_on_transport_error(what):
        async with _get_client().stream(
            'POST',
            '/tools/create-archive',
            json={'Resources': series_orthanc_ids, 'Synchronous': True},
            timeout=TRANSFER_TIMEOUT,
        ) as response:
            if not response.is_success:
                await response.aread()
                _raise_for_status(response, what)
            async for chunk in response.aiter_bytes(_ARCHIVE_CHUNK_SIZE):
                yield chunk


# ---------------------------------------------------------------------------
# Instances
# ---------------------------------------------------------------------------


class FileStream:
    """A file Orthanc is sending: its size, then its content chunk by chunk.

    It holds a connection of the worker's client: read ``chunks()`` to the end, or call ``aclose()``.
    """

    def __init__(self, response: httpx.Response):
        self._response = response
        length = response.headers.get('Content-Length')
        self.size: int | None = int(length) if length else None

    async def chunks(self) -> AsyncIterator[bytes]:
        try:
            async for chunk in self._response.aiter_bytes(_FILE_CHUNK_SIZE):
                yield chunk
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        await self._response.aclose()


async def open_instance_file(instance_orthanc_id: str, transcode: str | None = None) -> FileStream:
    """GET /instances/{id}/file: the complete DICOM file, streamed; with ``transcode``, converted by Orthanc to that transfer syntax.

    An instance can weigh more than a gigabyte, which must never be held in memory. Orthanc's errors are raised here,
    before the first byte, so that a response status can still depend on them.
    """
    path = f'/instances/{instance_orthanc_id}/file'
    params = {'transcode': transcode} if transcode else None
    client = _get_client()
    with _unavailable_on_transport_error(f'GET {path}'):
        response = await client.send(client.build_request('GET', path, params=params, timeout=CONTENT_TIMEOUT), stream=True)
        if not response.is_success:
            try:
                await response.aread()  # Orthanc's error body tells a storage failure apart
            finally:
                await response.aclose()
    _raise_for_status(response, f'GET {path}')
    return FileStream(response)


async def instance_rendered(instance_orthanc_id: str, params: dict, accept: str) -> bytes:
    """GET /instances/{id}/rendered: JPEG/PNG image, Orthanc params (quality, width, height, window-*)."""
    response = await _request(
        'GET',
        f'/instances/{instance_orthanc_id}/rendered',
        params=params,
        headers={'Accept': accept},
        timeout=CONTENT_TIMEOUT,
    )
    return response.content


async def rendered_instances_of_series(series_orthanc_id: str, media_type: str, params: dict | None = None) -> AsyncIterator[bytes]:
    """Yield every instance of the series rendered as an image, one at a time; those Orthanc cannot render (SR, PDF…)
    are skipped. An outage is still raised."""
    for instance in await series_instances(series_orthanc_id):
        try:
            yield await instance_rendered(instance['ID'], params or {}, media_type)
        except (OrthancNotFound, OrthancRejected):
            continue


async def instance_transfer_syntax(instance_orthanc_id: str) -> str | None:
    """GET /instances/{id}/metadata/TransferSyntax: the transfer syntax Orthanc stores the instance in, None if unrecorded."""
    try:
        response = await _request('GET', f'/instances/{instance_orthanc_id}/metadata/TransferSyntax')
    except OrthancNotFound:
        return None
    return response.text.strip() or None


async def instance_frame_raw(instance_orthanc_id: str, frame_index: int) -> bytes:
    """GET /instances/{id}/frames/{n}/raw: a single frame, in the stored transfer syntax; the index is 0-based on the Orthanc side."""
    return (await _request('GET', f'/instances/{instance_orthanc_id}/frames/{frame_index}/raw', timeout=CONTENT_TIMEOUT)).content


async def instance_tags(instance_orthanc_id: str) -> dict:
    """GET /instances/{id}/tags?simplify: keyword->value tags, without the pixel data."""
    return await _json('GET', f'/instances/{instance_orthanc_id}/tags', params={'simplify': 'true'})


async def post_instance(dicom: BinaryIO) -> dict:
    """POST /instances: store a raw DICOM instance. Returns Orthanc's answer: {ID, ParentPatient, ParentStudy, ParentSeries, Status}.

    ``dicom`` is a seekable binary file, sent from its start chunk by chunk: an instance can weigh more than a gigabyte,
    which must never be held in memory. Orthanc answers 400 for bytes it cannot parse as DICOM: raised as OrthancRejected.
    """
    dicom.seek(0, os.SEEK_END)
    size = dicom.tell()
    dicom.seek(0)
    stored = await _json(
        'POST',
        '/instances',
        content=_file_chunks(dicom),
        # A known length rather than a chunked body, which Orthanc's HTTP server may not accept.
        headers={'Content-Type': 'application/dicom', 'Content-Length': str(size)},
        timeout=TRANSFER_TIMEOUT,
    )
    _series_instances_cache.pop(stored.get('ParentSeries', ''), None)
    return stored


async def _file_chunks(file: BinaryIO) -> AsyncIterator[bytes]:
    """The file's content chunk by chunk, each read in a worker thread: a file on disk would otherwise stall the event loop."""
    while chunk := await asyncio.to_thread(file.read, _FILE_CHUNK_SIZE):
        yield chunk


async def delete_instance(instance_orthanc_id: str) -> None:
    """DELETE /instances/{id}."""
    await _request('DELETE', f'/instances/{instance_orthanc_id}')
    _series_instances_cache.clear()


# ---------------------------------------------------------------------------
# nginx: frames sent straight from Orthanc's DICOMweb plugin (apps.dicomweb.nginx)
# ---------------------------------------------------------------------------

# The root of Orthanc's DICOMweb plugin ("DicomWeb" > "Root" in Orthanc's configuration).
DICOMWEB_PLUGIN_ROOT = '/dicom-web'

# Debian's CA bundle, the one nginx checks Orthanc's certificate against when no private CA is configured.
_SYSTEM_CA_BUNDLE = '/etc/ssl/certs/ca-certificates.crt'


def nginx_upstream(name: str) -> str:
    """An nginx upstream block for Orthanc, whose connections stay open from one request to the next."""
    parts = urlsplit(_url_and_auth()[0])
    host = f'[{parts.hostname}]' if ':' in parts.hostname else parts.hostname
    port = parts.port or (443 if parts.scheme == 'https' else 80)
    return f'upstream {name} {{\n    server {host}:{port};\n    keepalive 16;\n}}\n'


def nginx_proxy(upstream: str, path: str) -> list[str]:
    """The nginx directives that send a request to ``path`` on Orthanc (nginx variables allowed) through ``upstream``
    (``nginx_upstream``): the same URL, credentials and TLS verification as this module's own client."""
    url, auth = _url_and_auth()
    parts = urlsplit(url)
    # The client's own Authorization header, its DICOMweb token, is never passed on to Orthanc.
    authorization = 'Basic ' + base64.b64encode(':'.join(auth).encode()).decode() if auth else ''
    lines = [
        f'proxy_pass {_nginx_quote(f"{parts.scheme}://{upstream}{parts.path}{path}")};',
        'proxy_http_version 1.1;',
        'proxy_set_header Connection "";',
        f'proxy_set_header Host {_nginx_quote(parts.netloc.rpartition("@")[2])};',
        f'proxy_set_header Authorization {_nginx_quote(authorization)};',
    ]
    if parts.scheme == 'https':
        lines += ['proxy_ssl_server_name on;', f'proxy_ssl_name {_nginx_quote(parts.hostname)};']
        config = settings.ORTHANC
        if config.get('CA_BUNDLE_PATH') or config.get('VERIFY_SSL', True):
            lines += [
                'proxy_ssl_verify on;',
                'proxy_ssl_verify_depth 5;',
                f'proxy_ssl_trusted_certificate {_nginx_quote(config.get("CA_BUNDLE_PATH") or _SYSTEM_CA_BUNDLE)};',
            ]
        else:
            lines.append('proxy_ssl_verify off;')
    return lines


def _nginx_quote(value: str) -> str:
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'
