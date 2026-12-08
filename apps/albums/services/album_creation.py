"""Creation of an album or a sub-album for an integration, through the REST API.

The web pages (``views.albums.create``) let their user choose the stewards in the form; here the caller becomes the only
steward, as the forms propose by default. An album exists only in Isengard: creating one touches nothing in Orthanc.
"""

import logging

from asgiref.sync import sync_to_async
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction
from django.utils import translation

from apps.albums.forms.album import AlbumForm
from apps.albums.forms.fields import album_steward_queryset
from apps.albums.models.album import Album
from apps.albums.models.project import Project

logger = logging.getLogger(__name__)


class AlbumRefused(Exception):
    """An album that cannot be created or changed: ``conflict`` when its name is taken by a sibling (a root
    album of the project, or a sub-album of the same album), ``message`` says why."""

    def __init__(self, message: str, conflict: bool = False):
        super().__init__(message)
        self.message = message
        self.conflict = conflict


async def create_album(user: AbstractBaseUser, project: Project, **details) -> Album:
    """Create a root album of ``project``, administered by ``user``; raises AlbumRefused when the form refuses it.

    ``user`` must administer ``project``: callers get it with ``access.get_project_for(..., admin=True)``. ``details`` are
    the fields of ``AlbumForm`` (``name``, ``description``, ``category``, ``curation_state``, ``keywords``, ``license``, ``reference``,
    ``contact_email``). ``user`` is made steward when they may be one (a project steward); a superuser who is not creates an
    album without steward, which the project stewards administer, as for ``create_sub_album``.
    """
    is_eligible = await album_steward_queryset(project).filter(pk=user.pk).aexists()
    album = await sync_to_async(_save_album)(project, None, details | {'stewards': [user.pk] if is_eligible else []})
    logger.info("User '%s' created the album '%s' of project %d through the API.", user.get_username(), album.album_id, project.pk)
    return album


async def create_sub_album(user: AbstractBaseUser, parent: Album, **details) -> Album:
    """Create a sub-album of ``parent`` in its project, administered by ``user``; raises AlbumRefused when the form refuses it.

    ``user`` must hold ``can_create_subalbum`` on ``parent``: callers get it with ``access.get_album_for``. ``user`` is made
    steward when they may be one (they see the parent through a membership or a stewardship); a superuser who is neither
    creates a sub-album without steward, which the project stewards administer.
    """
    is_eligible = await album_steward_queryset(parent.project, parent_id=parent.pk).filter(pk=user.pk).aexists()
    album = await sync_to_async(_save_album)(parent.project, parent, details | {'stewards': [user.pk] if is_eligible else []})
    logger.info("User '%s' created the sub-album '%s' of album '%s' through the API.", user.get_username(), album.album_id, parent.album_id)
    return album


def form_errors(form) -> AlbumRefused:
    """The errors of an invalid album form, as an AlbumRefused in English (``conflict`` for a name taken by a sibling)."""
    errors = form.errors.as_data()
    # The name is unique among siblings: a conflict a client resolves by reusing the existing album.
    conflict = any(error.code == 'unique' for error in errors.get('name', []))
    message = '; '.join(f'{field}: {" ".join(str(text) for error in field_errors for text in error.messages)}' for field, field_errors in errors.items())
    return AlbumRefused(message, conflict)


def form_data(details: dict) -> dict:
    """``details`` as the album forms read them: the keywords, a list through the API, are one comma-separated text."""
    if isinstance(details.get('keywords'), list):
        details = details | {'keywords': ', '.join(details['keywords'])}
    return details


def _save_album(project: Project, parent: Album | None, details: dict) -> Album:
    """Validate ``details`` with the form of the web pages and save the album with its stewards, in one transaction."""
    form = AlbumForm(form_data(details), project=project, parent=parent)
    # Messages of the REST API stay in English, whatever the Accept-Language of the call.
    with translation.override('en'):
        if not form.is_valid():
            raise form_errors(form)
    with transaction.atomic():
        album = form.save(commit=False)
        album.project = project
        album.parent = parent
        album.save()
        form.save_m2m()
    return album
