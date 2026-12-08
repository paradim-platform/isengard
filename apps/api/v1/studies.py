"""Study endpoints: search across every album the caller sees."""

from datetime import date

from ninja import Query, Router

from apps.albums.services.study_search import MIN_QUERY_LENGTH, SearchFilters, search_studies
from apps.api.auth import token_user
from apps.api.v1.schemas import StudyAlbumOut, StudyHitOut, StudySearchOut

router = Router(tags=['Studies'])

MAX_LIMIT = 200


@router.get(
    '/',
    response={200: StudySearchOut},
    summary='Search studies',
)
async def search(
    request,
    q: str = Query(..., min_length=MIN_QUERY_LENGTH, max_length=255),
    limit: int = Query(50, ge=1, le=MAX_LIMIT),
    modality: Query[list[str]] = None,
    date_from: date | None = None,
    date_to: date | None = None,
):
    """Return the studies of the albums the caller sees matching ``q``, at most ``limit``.

    Every word of ``q`` must appear, case-insensitively, in the patient ID, the patient name, the study description or the
    accession number; ``^`` separates words like a space, so ``john doe`` matches ``DOE^JOHN``. Studies are ordered by
    patient ID, latest first. Each study lists its modalities and the albums the caller sees that hold one of its series.
    ``modality``, repeatable, keeps the studies with a series of one of these modalities in an album the caller sees;
    ``date_from`` and ``date_to`` bound the study date. ``has_more`` is true when more studies match: refine ``q`` rather
    than paging.
    """
    filters = SearchFilters(modalities=tuple(sorted({value.strip() for value in modality or [] if value.strip()})), date_from=date_from, date_to=date_to)
    hits, has_more = await search_studies(token_user(request), q, limit=limit, filters=filters)
    return StudySearchOut(
        items=[
            StudyHitOut(
                orthanc_id=hit.study.orthanc_id,
                uid=hit.study.uid,
                patient_id=hit.study.patient_id,
                patient_name=hit.study.patient_name,
                date=hit.study.date,
                description=hit.study.description,
                accession_number=hit.study.accession_number,
                modalities=hit.modalities,
                albums=[StudyAlbumOut(album_id=album.album_id, name=album.name, project_id=album.project_id, project_name=album.project.name) for album in hit.albums],
            )
            for hit in hits
        ],
        has_more=has_more,
    )
