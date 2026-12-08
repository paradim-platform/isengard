import logging

from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import redirect

from apps.albums.services.access import get_project_for
from apps.albums.services.removal import delete_project as delete_project_and_orphans

logger = logging.getLogger(__name__)


async def delete_project(request: HttpRequest, project_id: int) -> HttpResponse:
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])

    user = await request.auser()
    project = await get_project_for(user, project_id, admin=True)

    # Local only: the series no album of another project holds are deleted from Isengard, their files stay in Orthanc.
    await delete_project_and_orphans(project)
    logger.info("User '%s' deleted project with the associated ID: '%s'", user.username, project_id)

    return redirect('list_projects')
