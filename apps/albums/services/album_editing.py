"""Change of an album's details through the REST API: the fields of the details form of its settings page.

The rules are those of the page (``forms.album.AlbumDetailsForm``): a name unique among its siblings (the root
albums of the project, or the sub-albums of the same album), a category among those
of an album holding series (``Album.Category.with_series``), a frozen album keeping the Snapshot category and a folder the
Folder one. The stewards and the members are not details: they are set
in the access table (``services.members`` for the API). Local only: nothing changes in Orthanc.
"""

import logging

from asgiref.sync import sync_to_async
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import transaction
from django.utils import translation

from apps.albums.forms.album import AlbumDetailsForm
from apps.albums.models.album import Album
from apps.albums.services.album_creation import form_data, form_errors

logger = logging.getLogger(__name__)

# The details a client may change, as named by AlbumDetailsForm.
DETAILS = ('name', 'description', 'category', 'curation_state', 'keywords', 'license', 'reference', 'contact_email')


async def update_album(user: AbstractBaseUser, album: Album, **changes) -> Album:
    """Apply ``changes`` (some of ``DETAILS``) to ``album``, the others kept; raises AlbumRefused when the form refuses them.

    ``user`` must hold ``can_manage_settings`` on ``album``: callers get it with ``access.get_album_for``.
    """
    unknown = set(changes) - set(DETAILS)
    if unknown:
        raise ValueError(f'Not a detail of an album: {", ".join(sorted(unknown))}')
    await sync_to_async(_save_details)(album, changes)
    logger.info("User '%s' edited the details %s of album '%s' through the API.", user.get_username(), sorted(changes), album.album_id)
    return album


def _save_details(album: Album, changes: dict) -> None:
    current = {
        'name': album.name,
        'description': album.description,
        'category': album.category,
        'curation_state': album.curation_state,
        'keywords': [keyword.name for keyword in album.keywords.all()],
        'license': album.license,
        'reference': album.reference,
        'contact_email': album.contact_email,
    }
    form = AlbumDetailsForm(form_data(current | changes), instance=album)
    with translation.override('en'):
        if not form.is_valid():
            raise form_errors(form)
    with transaction.atomic():
        form.save()
