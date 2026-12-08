"""
WADO-RS — Web Access to DICOM Objects (PS3.18 §10.4).

Endpoints:
    GET /api/dicomweb/studies/<study_uid>                                                retrieve_study
    GET /api/dicomweb/studies/<study_uid>/rendered                                       retrieve_study_rendered
    GET /api/dicomweb/studies/<study_uid>/metadata                                       retrieve_study_metadata
    GET /api/dicomweb/studies/<study_uid>/series/<series_uid>                            retrieve_series
    GET /api/dicomweb/studies/<study_uid>/series/<series_uid>/rendered                   retrieve_series_rendered
    GET /api/dicomweb/studies/<study_uid>/series/<series_uid>/metadata                   retrieve_series_metadata
    GET /api/dicomweb/studies/<study_uid>/series/<series_uid>/instances/<instance_uid>              retrieve_instance
    GET /api/dicomweb/studies/<study_uid>/series/<series_uid>/instances/<instance_uid>/rendered     retrieve_instance_rendered
    GET /api/dicomweb/studies/<study_uid>/series/<series_uid>/instances/<instance_uid>/metadata     retrieve_instance_metadata
    GET /api/dicomweb/studies/<study_uid>/series/<series_uid>/instances/<instance_uid>/frames/<frames>  retrieve_frames
    GET /api/dicomweb/frames-authorization/studies/<study_uid>/series/<series_uid>       authorize_frames (nginx only)

All endpoints:
  1. Require a valid Bearer token with can_read=True (@dicomweb_auth); the three metadata endpoints also accept
     can_read_metadata=True, metadata read access (@dicomweb_auth(metadata=True)).
  2. Validate the Accept header according to the endpoint type:
       - binary endpoints   → multipart/related; type="application/dicom" or */*
       - metadata endpoints → application/dicom+json or */*
       - rendered endpoints → image/*, video/*, text/*, or */*
  3. Verify the requested study/series is linked to the token's album.
  4. Fetch the requested content from Orthanc.

Note on instance_uid: DICOM SOPInstanceUIDs are not stored in the local DB. An instance
is resolved in Orthanc among the instances of the requested series only, once that series
is validated as part of the album: an instance of any other series, another album's
included, is answered with 404.
"""

import asyncio
import json

from django.http import HttpRequest, HttpResponse, HttpResponseBase
from django.utils import timezone

from apps.core.models.series import Series
from apps.core.models.study import Study
from apps.core.services import orthanc
from apps.core.services.concurrency import gather_bounded
from apps.core.services.ingestion import temporary_file
from apps.dicomweb.api.responses import (
    multipart_related_file_stream,
    multipart_related_response,
    multipart_related_stream,
    peek_stream,
    to_dicom_json,
)
from apps.dicomweb.auth import dicomweb_auth
from apps.dicomweb.exceptions import dicomweb_400, dicomweb_403, dicomweb_404
from apps.dicomweb.transfer_syntax import frame_media_type, frame_transfer_syntax, read_frames
from apps.dicomweb.utils import (
    _accepted_media_types,
    validate_series_in_scope,
    validate_study_in_scope,
    validate_wado_binary_accept,
    validate_wado_metadata_accept,
    validate_wado_rendered_accept,
)

# ---------------------------------------------------------------------------
# Study-level endpoints
# ---------------------------------------------------------------------------


@dicomweb_auth
async def retrieve_study(request: HttpRequest, study_uid: str) -> HttpResponseBase:
    """
    WADO-RS — Retrieve all instances in a study as multipart/related DICOM (PS3.18 §10.4.1).

    Path parameters:
        study_uid — DICOM StudyInstanceUID

    Accept: multipart/related; type="application/dicom" or */*

    The instances are streamed, each one chunk by chunk: a whole study, and even a single
    instance, can weigh gigabytes, which must never be assembled in memory.
    """
    if err := validate_wado_binary_accept(request):
        return err
    if err := await validate_study_in_scope(study_uid, request.dicomweb_token):
        return err

    study = await Study.objects.aget(uid=study_uid)
    scope = await request.dicomweb_token.scoped_series()
    album_series = scope.filter(study=study)

    # Everything that can fail is resolved here, before the first byte goes out:
    # once streaming has started the status code can no longer be changed.
    instance_ids = []
    async for series in album_series:
        instance_ids += [i['ID'] for i in await orthanc.series_instances(series.orthanc_id)]

    async def files():
        for instance_id in instance_ids:
            yield await orthanc.open_instance_file(instance_id)

    return multipart_related_file_stream(files(), 'application/dicom')


@dicomweb_auth
async def retrieve_study_rendered(request: HttpRequest, study_uid: str) -> HttpResponseBase:
    """
    WADO-RS — Retrieve rendered representations for all instances in a study (PS3.18 §10.4.1.1).

    Path parameters:
        study_uid — DICOM StudyInstanceUID

    Accept: image/jpeg (default), image/png, image/gif, image/jp2, */*
    """
    if err := validate_wado_rendered_accept(request):
        return err
    if err := await validate_study_in_scope(study_uid, request.dicomweb_token):
        return err

    media_type = _rendered_media_type(request)
    params = _orthanc_rendered_params(request)

    study = await Study.objects.aget(uid=study_uid)
    scope = await request.dicomweb_token.scoped_series()
    series_ids = [s.orthanc_id async for s in scope.filter(study=study)]

    async def rendered():
        for series_orthanc_id in series_ids:
            async for part in orthanc.rendered_instances_of_series(series_orthanc_id, media_type, params):
                yield part

    parts = await peek_stream(rendered())
    if parts is None:
        return dicomweb_404(f"No renderable instances found for study '{study_uid}'")
    return multipart_related_stream(parts, media_type)


@dicomweb_auth(metadata=True)
async def retrieve_study_metadata(request: HttpRequest, study_uid: str) -> HttpResponse:
    """
    WADO-RS — Retrieve DICOM metadata for all instances in a study as JSON (PS3.18 §10.4.1.3).

    Path parameters:
        study_uid — DICOM StudyInstanceUID

    Accept: application/dicom+json or */*

    A JSON array of DICOM datasets (one per instance), encoded according to PS3.18 Annex F, series after series in the
    order of their SeriesInstanceUID, each in the order Orthanc lists its instances. Only the series of the study in the
    token's scope are read: the study may hold others, of another album or left out of this one, which are never answered.
    """
    if err := validate_wado_metadata_accept(request):
        return err
    if err := await validate_study_in_scope(study_uid, request.dicomweb_token):
        return err

    study = await Study.objects.aget(uid=study_uid)
    scope = await request.dicomweb_token.scoped_series()
    series_ids = [s.orthanc_id async for s in scope.filter(study=study).order_by('uid')]
    # A study can hold dozens of series and thousands of instances: a few Orthanc calls at a time, as for a series.
    instances = [instance['ID'] for listing in await gather_bounded(orthanc.series_instances, series_ids) for instance in listing]
    datasets = [to_dicom_json(tags) for tags in await gather_bounded(orthanc.instance_tags, instances)]
    if not datasets:
        return dicomweb_404(f"No instances found for study '{study_uid}'")
    return HttpResponse(json.dumps(datasets), content_type='application/dicom+json')


# ---------------------------------------------------------------------------
# Series-level endpoints
# ---------------------------------------------------------------------------


@dicomweb_auth
async def retrieve_series(request: HttpRequest, study_uid: str, series_uid: str) -> HttpResponseBase:
    """
    WADO-RS — Retrieve all instances in a series as multipart/related DICOM (PS3.18 §10.4.1).

    Path parameters:
        study_uid  — DICOM StudyInstanceUID
        series_uid — DICOM SeriesInstanceUID

    Accept: multipart/related; type="application/dicom" or */*
    """
    if err := validate_wado_binary_accept(request):
        return err
    if err := await validate_series_in_scope(series_uid, study_uid, request.dicomweb_token):
        return err
    series = await Series.objects.aget(uid=series_uid)
    instance_ids = [i['ID'] for i in await orthanc.series_instances(series.orthanc_id)]

    async def files():
        for instance_id in instance_ids:
            yield await orthanc.open_instance_file(instance_id)

    return multipart_related_file_stream(files(), 'application/dicom')


@dicomweb_auth
async def retrieve_series_rendered(request: HttpRequest, study_uid: str, series_uid: str) -> HttpResponseBase:
    """
    WADO-RS — Retrieve rendered representations for all instances in a series (PS3.18 §10.4.1.1).

    Path parameters:
        study_uid  — DICOM StudyInstanceUID
        series_uid — DICOM SeriesInstanceUID

    Accept: image/jpeg (default), image/png, image/gif, image/jp2, */*
    """
    if err := validate_wado_rendered_accept(request):
        return err
    if err := await validate_series_in_scope(series_uid, study_uid, request.dicomweb_token):
        return err

    media_type = _rendered_media_type(request)
    params = _orthanc_rendered_params(request)

    series = await Series.objects.aget(uid=series_uid)
    parts = await peek_stream(orthanc.rendered_instances_of_series(series.orthanc_id, media_type, params))
    if parts is None:
        return dicomweb_404(f"No renderable instances found for series '{series_uid}'")
    return multipart_related_stream(parts, media_type)


@dicomweb_auth(metadata=True)
async def retrieve_series_metadata(request: HttpRequest, study_uid: str, series_uid: str) -> HttpResponse:
    """
    WADO-RS — Retrieve DICOM metadata for all instances in a series as JSON (PS3.18 §10.4.1.3).

    Path parameters:
        study_uid  — DICOM StudyInstanceUID
        series_uid — DICOM SeriesInstanceUID

    Accept: application/dicom+json or */*

    The metadata response is a JSON array of DICOM datasets (one per instance),
    encoded according to PS3.18 Annex F, with bulk data replaced by BulkDataURI references.
    """
    if err := validate_wado_metadata_accept(request):
        return err
    if err := await validate_series_in_scope(series_uid, study_uid, request.dicomweb_token):
        return err

    series = await Series.objects.aget(uid=series_uid)
    instances = await orthanc.series_instances(series.orthanc_id)
    # One Orthanc call per instance: a few at a time rather than one after the other, a series having hundreds of them.
    datasets = [to_dicom_json(tags) for tags in await gather_bounded(orthanc.instance_tags, [inst['ID'] for inst in instances])]
    if not datasets:
        return dicomweb_404(f"No instances found for series '{series_uid}'")
    return HttpResponse(json.dumps(datasets), content_type='application/dicom+json')


# ---------------------------------------------------------------------------
# Instance-level endpoints
# ---------------------------------------------------------------------------


@dicomweb_auth
async def retrieve_instance(request: HttpRequest, study_uid: str, series_uid: str, instance_uid: str) -> HttpResponseBase:
    """
    WADO-RS — Retrieve a single DICOM instance (PS3.18 §10.4.1).

    Path parameters:
        study_uid    — DICOM StudyInstanceUID
        series_uid   — DICOM SeriesInstanceUID
        instance_uid — DICOM SOPInstanceUID

    Accept: multipart/related; type="application/dicom" or */*

    Note: the instance must belong to the series, itself validated as part of the album.
    """
    if err := validate_wado_binary_accept(request):
        return err
    if err := await validate_series_in_scope(series_uid, study_uid, request.dicomweb_token):
        return err
    instance_oid = await _instance_orthanc_id(series_uid, instance_uid)
    if instance_oid is None:
        return dicomweb_404(f"Instance '{instance_uid}' not found in series '{series_uid}'")
    # Opened before the response starts: an Orthanc error can still be its status.
    file = await orthanc.open_instance_file(instance_oid)

    async def files():
        yield file

    return multipart_related_file_stream(files(), 'application/dicom')


@dicomweb_auth
async def retrieve_instance_rendered(request: HttpRequest, study_uid: str, series_uid: str, instance_uid: str) -> HttpResponse:
    """
    WADO-RS — Retrieve a rendered representation of a single instance (PS3.18 §10.4.1.1).

    Path parameters:
        study_uid    — DICOM StudyInstanceUID
        series_uid   — DICOM SeriesInstanceUID
        instance_uid — DICOM SOPInstanceUID

    Accept: image/jpeg (default), image/png, image/gif, image/jp2, */*

    Query parameters (PS3.18 §10.4.1.1.2):
        annotation — "patient" or "technique" — add burned-in annotations
        quality    — integer 1-100 — lossy quality factor
        viewport   — vw,vh or sx,sy,sw,sh — resize/crop
        window     — centre,width,shape — window levelling
    """
    if err := validate_wado_rendered_accept(request):
        return err
    if err := await validate_series_in_scope(series_uid, study_uid, request.dicomweb_token):
        return err

    instance_oid = await _instance_orthanc_id(series_uid, instance_uid)
    if instance_oid is None:
        return dicomweb_404(f"Instance '{instance_uid}' not found in series '{series_uid}'")

    media_type = _rendered_media_type(request)
    params = _orthanc_rendered_params(request)

    rendered = await orthanc.instance_rendered(instance_oid, params, media_type)
    return HttpResponse(rendered, content_type=media_type)


@dicomweb_auth(metadata=True)
async def retrieve_instance_metadata(request: HttpRequest, study_uid: str, series_uid: str, instance_uid: str) -> HttpResponse:
    """
    WADO-RS — Retrieve DICOM metadata for a single instance as JSON (PS3.18 §10.4.1.3).

    Path parameters:
        study_uid    — DICOM StudyInstanceUID
        series_uid   — DICOM SeriesInstanceUID
        instance_uid — DICOM SOPInstanceUID

    Accept: application/dicom+json or */*

    The metadata response is a single DICOM dataset encoded per PS3.18 Annex F,
    with bulk data (pixel data, waveforms, etc.) replaced by BulkDataURI references.
    """
    if err := validate_wado_metadata_accept(request):
        return err
    if err := await validate_series_in_scope(series_uid, study_uid, request.dicomweb_token):
        return err
    instance_oid = await _instance_orthanc_id(series_uid, instance_uid)
    if instance_oid is None:
        return dicomweb_404(f"Instance '{instance_uid}' not found in series '{series_uid}'")
    return HttpResponse(json.dumps([to_dicom_json(await orthanc.instance_tags(instance_oid))]), content_type='application/dicom+json')


# ---------------------------------------------------------------------------
# Frame-level endpoint
# ---------------------------------------------------------------------------


@dicomweb_auth
async def retrieve_frames(request: HttpRequest, study_uid: str, series_uid: str, instance_uid: str, frames: str) -> HttpResponse:
    """
    WADO-RS — Retrieve specific frames from a multi-frame instance (PS3.18 §10.4.1.2).

    Path parameters:
        study_uid    — DICOM StudyInstanceUID
        series_uid   — DICOM SeriesInstanceUID
        instance_uid — DICOM SOPInstanceUID
        frames       — comma-separated 1-based frame numbers (e.g. "1,2,3")

    Accept: multipart/related; type="application/octet-stream" (or an image media type), with or without transfer-syntax.

    The frames go in the transfer syntax Orthanc stores them in when the client accepts it (transfer-syntax=*, what viewers
    ask), labelled with it; in Explicit VR Little Endian otherwise, Orthanc transcoding a compressed instance first
    (apps.dicomweb.transfer_syntax). Frame numbers must be positive integers; an out-of-range one is a 404.
    """
    if err := validate_wado_binary_accept(request):
        return err
    if err := await validate_series_in_scope(series_uid, study_uid, request.dicomweb_token):
        return err

    instance_oid = await _instance_orthanc_id(series_uid, instance_uid)
    if instance_oid is None:
        return dicomweb_404(f"Instance '{instance_uid}' not found in series '{series_uid}'")

    try:
        frame_numbers = [int(f) for f in frames.split(',') if f]
    except ValueError:
        frame_numbers = []
    if not frame_numbers or any(n < 1 for n in frame_numbers):
        return dicomweb_400('Frame numbers must be positive integers')

    transfer_syntax, transcode = frame_transfer_syntax(await orthanc.instance_transfer_syntax(instance_oid), request.META.get('HTTP_ACCEPT', ''))
    try:
        if transcode:
            parts = await _transcoded_frames(instance_oid, [n - 1 for n in frame_numbers], transfer_syntax)
        else:
            parts = [await orthanc.instance_frame_raw(instance_oid, n - 1) for n in frame_numbers]
    except (orthanc.OrthancNotFound, IndexError):
        return dicomweb_404(f"Frame out of range for instance '{instance_uid}'")

    return multipart_related_response(parts, f'{frame_media_type(transfer_syntax)}; transfer-syntax={transfer_syntax}')


async def _transcoded_frames(instance_oid: str, indices: list[int], transfer_syntax: str) -> list[bytes]:
    """The frames of these 0-based ``indices``, read from the instance Orthanc transcodes to ``transfer_syntax``.

    The file is spooled to a temporary file (memory, then disk beyond FILE_UPLOAD_MAX_MEMORY_SIZE), never held whole in
    memory: an instance can weigh more than a gigabyte. Only the frames asked for are read back.
    """
    stream = await orthanc.open_instance_file(instance_oid, transcode=transfer_syntax)
    with temporary_file() as file:
        async for chunk in stream.chunks():
            await asyncio.to_thread(file.write, chunk)
        return await asyncio.to_thread(read_frames, file, indices)


# How long nginx lets a token read the frames of a series without asking again (apps.dicomweb.nginx): revoking the token,
# or its creator losing access, reaches the frames of a series already open within this delay.
FRAMES_AUTHORIZATION_TTL = 300


@dicomweb_auth
async def authorize_frames(request: HttpRequest, study_uid: str, series_uid: str) -> HttpResponse:
    """
    Whether the token may read the frames of this series, asked by nginx (auth_request) before it fetches them straight
    from Orthanc's DICOMweb plugin (apps.dicomweb.nginx). Not a DICOMweb endpoint.

    204: yes, with X-Accel-Expires, how long nginx keeps that answer for this token and series (FRAMES_AUTHORIZATION_TTL,
    never beyond the token's expiration). Any other answer is not kept, and nginx lets retrieve_frames serve the request.

    The plugin finds an instance by its UIDs, within the study and the series of the URL, where Isengard knows a series by
    its Orthanc ID: the frames are only handed over when Orthanc holds no other series with this UID.
    """
    if err := await validate_series_in_scope(series_uid, study_uid, request.dicomweb_token):
        return err
    series = await Series.objects.aget(uid=series_uid)
    if not await orthanc.is_only_series_with_uid(series.orthanc_id, series_uid):
        return dicomweb_403(f"Orthanc holds another series with the UID '{series_uid}': its frames are served by Isengard")

    remaining = (request.dicomweb_token.expiration_date - timezone.now()).total_seconds()
    response = HttpResponse(status=204)
    response['X-Accel-Expires'] = str(max(0, min(FRAMES_AUTHORIZATION_TTL, int(remaining))))
    return response


async def _instance_orthanc_id(series_uid: str, instance_uid: str) -> str | None:
    """Orthanc ID of the instance, looked up among the instances of the series only (validated beforehand as part of the album)."""
    series = await Series.objects.aget(uid=series_uid)
    return await orthanc.find_instance_in_series(series.orthanc_id, instance_uid)


def _rendered_media_type(request: HttpRequest) -> str:
    """PNG when explicitly requested, JPEG otherwise (the WADO-RS default)."""
    return 'image/png' if 'image/png' in _accepted_media_types(request) else 'image/jpeg'


def _orthanc_rendered_params(request: HttpRequest) -> dict:
    """Map the DICOMweb query params (§10.4.1.1.2) onto Orthanc's /rendered ones.

    quality is passed through as-is; viewport "vw,vh" → width/height;
    window "center,width[,shape]" → window-center/window-width (shape ignored).
    The crop form of viewport (sx,sy,sw,sh) has no Orthanc equivalent: ignored.
    """
    params = {}
    if 'quality' in request.GET:
        params['quality'] = request.GET['quality']
    if 'viewport' in request.GET:
        dims = request.GET['viewport'].split(',')
        if len(dims) == 2:
            params['width'], params['height'] = dims
    if 'window' in request.GET:
        window = request.GET['window'].split(',')
        if len(window) >= 2:
            params['window-center'], params['window-width'] = window[0], window[1]
    return params
