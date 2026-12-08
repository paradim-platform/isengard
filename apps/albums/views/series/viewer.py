"""Opening studies in the viewer, which is the external viewer (apps/external_viewer).

It is launched as by "Open in external viewer", with a JWT that reads the studies it opens only.
With no external viewer configured, the album pages show no viewer link and these views answer 404.
"""

from django.conf import settings
from django.http import Http404, HttpRequest, HttpResponse
from django.views.decorators.http import require_GET

from apps.albums.services.access import get_album_for, scoped_study, series_scope
from apps.albums.services.study_filters import StudyFilters, album_patient_study_uids
from apps.external_viewer import launch as external_viewer
from apps.external_viewer.views import redirect_to_viewer


async def open_viewer(request: HttpRequest, album_id: str, study_id: str) -> HttpResponse:
    """Open the study, as the album shows it, in the external viewer.

    On a sub-album, the JWT also reaches the study's series inherited from its parent albums: a viewer can only display
    a segmentation with the images it refers to.
    """
    user = await request.auser()
    album = await get_album_for(user, album_id)
    study = await scoped_study(user, album, study_id)

    if not external_viewer.enabled():
        raise Http404('No viewer is configured.')

    return await redirect_to_viewer(user, album, [study.uid])


# GET only: a HEAD would mint a JWT and log a launch without opening anything.
@require_GET
async def open_patient_viewer(request: HttpRequest, album_id: str) -> HttpResponse:
    """Open the studies of one patient of the patient view (``patient``, exactly) together in the external viewer: the eye
    icon of a patient row.

    The studies its row lists, with the filters of the page, the latest first (the current study of a viewer that compares
    them), at most settings.EXTERNAL_VIEWER['MAX_STUDIES']. The JWT reads those studies only, as the album shows them to the
    user (inherited series included, as for one study), and never pushes. It does not name the patient: their ID stays out
    of a token a viewer and its proxies see.

    404 without a patient, for the studies without a patient ID (they are not one patient), or when no listed study is left.
    """
    user = await request.auser()
    album = await get_album_for(user, album_id)

    filters = StudyFilters.from_query(request.GET)
    if not filters.exact_patient_id:
        raise Http404('No patient given')
    if not external_viewer.enabled():
        raise Http404('No viewer is configured.')

    # The patient ID comes from the client: only the studies of the series the album shows the user are looked up.
    series = await series_scope(user, album, inherited=not filters.own_only)
    study_uids = await album_patient_study_uids(series, filters, settings.EXTERNAL_VIEWER['MAX_STUDIES'])
    if not study_uids:
        raise Http404('No study of this patient in the album')

    return await redirect_to_viewer(user, album, study_uids)
