"""Favorite albums: the albums a user starred, listed at the top of the projects page.

A favorite is a bookmark, not a permission: every read goes through ``access.visible_albums``, so an album the user no
longer sees disappears from their favorites without the favorite being deleted.
"""

from django.contrib.auth.base_user import AbstractBaseUser
from django.db.models.functions import Lower

from apps.albums.models.album import Album
from apps.albums.models.favorite_album import FavoriteAlbum
from apps.albums.models.project import Project
from apps.albums.services.access import visible_albums


async def favorite_albums(user: AbstractBaseUser) -> list[Album]:
    """The albums ``user`` starred and still sees, with their project, ordered by project then name. One query."""
    # Visibility as a subquery, as the study search does: the joins of ``visible_albums`` stay out of this query.
    albums = Album.objects.filter(pk__in=visible_albums(user).values('pk'), favorites__user=user).select_related('project')
    return [album async for album in albums.order_by(Lower('project__name'), Lower('name'), 'pk')]


async def favorite_album_ids(user: AbstractBaseUser, project: Project) -> set[int]:
    """The primary keys of the albums of ``project`` that ``user`` starred, for the stars of the project's album table. One query."""
    return {pk async for pk in FavoriteAlbum.objects.filter(user=user, album__project=project).values_list('album_id', flat=True)}


async def is_favorite(user: AbstractBaseUser, album: Album) -> bool:
    return await FavoriteAlbum.objects.filter(user=user, album=album).aexists()


async def set_favorite(user: AbstractBaseUser, album: Album, favorite: bool) -> None:
    """Star or unstar ``album`` for ``user``; doing it twice changes nothing. ``album`` must be visible to ``user`` (``access.get_album_for``)."""
    if favorite:
        await FavoriteAlbum.objects.aget_or_create(user=user, album=album)
    else:
        await FavoriteAlbum.objects.filter(user=user, album=album).adelete()
