from http import HTTPStatus

from asgiref.sync import sync_to_async
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from apps.albums.forms.access import ProjectAccessForm
from apps.albums.forms.project import ProjectDetailsForm
from apps.albums.models.project import Project
from apps.albums.services.access import get_project_for


def settings_next_url(request: HttpRequest) -> str:
    """The page the settings page goes back to (project page or project list), passed as ?next= and kept by its form. Only local URLs are followed."""
    next_url = request.POST.get('next') or request.GET.get('next', '')
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        next_url = reverse('list_projects')
    return next_url


def _forms(project: Project, data=None) -> tuple[ProjectDetailsForm, ProjectAccessForm]:
    return ProjectDetailsForm(data, instance=project), ProjectAccessForm(data, project=project)


def _save(form: ProjectDetailsForm, access: ProjectAccessForm) -> bool:
    """Validates and saves the details and the access table together."""
    if not (form.is_valid() & access.is_valid()):
        return False
    with transaction.atomic():
        form.save()
        access.save()
    return True


async def edit_project(request: HttpRequest, project_id: int) -> HttpResponse:
    """The settings page of a project: its details and its access table (stewards and members), saved together."""
    project = await get_project_for(await request.auser(), project_id, admin=True)
    next_url = settings_next_url(request)

    if request.method == 'POST':
        form, access = await sync_to_async(_forms)(project, request.POST)
        if await sync_to_async(_save)(form, access):
            return redirect(next_url)
        status = HTTPStatus.BAD_REQUEST
    elif request.method == 'GET':
        form, access = await sync_to_async(_forms)(project)
        status = HTTPStatus.OK
    else:
        return HttpResponseNotAllowed(['GET', 'POST'])

    context = {
        'project': project,
        'form': form,
        'access': access,
        'rows': await sync_to_async(access.rows)(),
        'next_url': next_url,
    }
    return TemplateResponse(request, 'edit_project.html', context, status=status)
