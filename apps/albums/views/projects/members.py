from urllib.parse import urlencode

from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.urls import reverse

from apps.albums.services.access import get_project_for
from apps.albums.views.projects.edit import settings_next_url


async def manage_project_members(request: HttpRequest, project_id: int) -> HttpResponse:
    """The members are managed in the access table of the settings page (``edit_project``): an old link opens it."""
    if request.method != 'GET':
        return HttpResponseNotAllowed(['GET'])
    project = await get_project_for(await request.auser(), project_id, admin=True)
    query = urlencode({'next': settings_next_url(request)})
    return HttpResponseRedirect(f'{reverse("edit_project", args=[project.id])}?{query}#members')
