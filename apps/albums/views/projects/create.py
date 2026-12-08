from http import HTTPStatus

from asgiref.sync import sync_to_async
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import redirect
from django.template.response import TemplateResponse

from apps.albums.forms.project import ProjectForm
from apps.albums.models import Album, Project, ProjectMembership
from apps.albums.services.access import can_create_project


async def create_project(request: HttpRequest) -> HttpResponse:
    user = await request.auser()
    if not can_create_project(user):
        raise PermissionDenied

    if request.method == 'POST':
        form = ProjectForm(request.POST)

        if await sync_to_async(form.is_valid)():
            await sync_to_async(_create_project_with_source_album)(form, user)

            return redirect('list_projects')
        else:
            status_code = HTTPStatus.BAD_REQUEST

    elif request.method == 'GET':
        initial = {'stewards': [user.pk]}
        form = ProjectForm(initial=initial)
        status_code = HTTPStatus.OK

    else:
        return HttpResponseNotAllowed(['GET', 'POST'])

    return TemplateResponse(
        request,
        'create_project.html',
        context={'form': form},
        status=status_code,
    )


@transaction.atomic
def _create_project_with_source_album(form: ProjectForm, creator) -> Project:
    project = form.save()
    source_album = Album.objects.create(
        name=f'{project.name} - source',
        category=Album.Category.ACQUISITION,
        project=project,
        # The source album of a public project is visible to everyone, like the project itself.
        public=project.public,
    )
    # The creator stewards the source album. Album stewards are chosen among the project's stewards and members
    # (album_steward_queryset), so a creator who did not make themselves a project steward joins it as a member.
    source_album.stewards.add(creator)
    if not project.stewards.filter(pk=creator.pk).exists():
        ProjectMembership.objects.get_or_create(project=project, user=creator)
    return project
