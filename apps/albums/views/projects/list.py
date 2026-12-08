from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse

from apps.albums.services.favorites import favorite_albums
from apps.albums.services.project_filters import DEFAULT_SORT, SORT_FIELDS, filtered_projects
from apps.albums.services.sorting import Sort


async def list_projects(request: HttpRequest) -> HttpResponse:
    search = request.GET.get('search', '').strip()
    visibility = request.GET.get('visibility', '')
    sort = Sort.from_query(request.GET.get('sort'), SORT_FIELDS, DEFAULT_SORT)
    user = await request.auser()

    queryset = filtered_projects(user=user, search=search, visibility=visibility, sort=sort)
    projects = [project async for project in queryset]

    context = {'projects': projects, 'search': search, 'visibility': visibility, 'sort': sort}

    if request.headers.get('HX-Request'):
        return TemplateResponse(request, 'partials/project_table.html', context)

    # Above the filters, untouched by them: the albums the user starred on their pages.
    context['favorite_albums'] = await favorite_albums(user)
    return TemplateResponse(request, 'projects.html', context)
