import secrets
from datetime import datetime

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.crypto import sha256_hex

from .token import BaseToken, BaseTokenQuerySet, default_expiration_date


def _generate_raw_token() -> str:
    """Generate a 32-byte (64-char hex) cryptographically secure random token."""
    return secrets.token_hex(32)


class UserToken(BaseToken):
    """Personal API token for a user, scoped to the user (not to a specific album).

    The raw token value is **never stored**. It is returned once at creation time and must
    be communicated to the user immediately.
    """

    name = models.CharField(max_length=255)
    description = models.CharField(max_length=255, blank=True)

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='api_tokens')

    objects = BaseTokenQuerySet.as_manager()

    class Meta:
        verbose_name = _('User API Token')
        verbose_name_plural = _('User API Tokens')
        ordering = ['-created_at']

    def __str__(self) -> str:
        return f'{self.user} — {self.name}'

    @classmethod
    def create_token(cls, user, name: str, description: str = '', expiration_date: datetime | None = None) -> tuple['UserToken', str]:
        """Create a new token and return (instance, raw_token); it expires at ``expiration_date``, by default in a month.

        The raw token is only available at this point — it is not stored.
        Use ``acreate_token`` in async contexts.
        """
        raw = _generate_raw_token()
        token = cls.objects.create(
            hash_token=sha256_hex(raw),
            name=name,
            description=description,
            expiration_date=expiration_date or default_expiration_date(),
            user=user,
        )
        return token, raw

    @classmethod
    async def acreate_token(cls, user, name: str, description: str = '', expiration_date: datetime | None = None) -> tuple['UserToken', str]:
        """Async version of ``create_token``. Returns (instance, raw_token)."""
        raw = _generate_raw_token()
        token = await cls.objects.acreate(
            hash_token=sha256_hex(raw),
            name=name,
            description=description,
            expiration_date=expiration_date or default_expiration_date(),
            user=user,
        )
        return token, raw
