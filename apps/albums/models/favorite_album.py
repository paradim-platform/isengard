from django.conf import settings
from django.db import models

from .album import Album


class FavoriteAlbum(models.Model):
    """An album a user starred, listed at the top of their projects page. Local to Isengard: nothing in Orthanc.

    A favorite does not grant anything: an album the user no longer sees is left out of their favorites
    (``services.favorites``), and the favorite comes back if they see it again.
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='favorite_albums')
    album = models.ForeignKey(Album, on_delete=models.CASCADE, related_name='favorites')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'album'], name='unique_favorite_album')]

    def __str__(self) -> str:
        return f'{self.user} ★ {self.album}'
