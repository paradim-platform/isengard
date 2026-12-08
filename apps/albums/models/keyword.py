import re

from django.db import models
from django.db.models.functions import Lower
from django.utils.translation import gettext_lazy as _


class Keyword(models.Model):
    """A word describing albums (FEAT-06): a modality, an organ, a protocol, a cohort. Shared by every project, written as
    its first author did, and unique whatever the case: "MRI" and "mri" are one keyword."""

    MAX_LENGTH = 64

    name = models.CharField(_('name'), max_length=MAX_LENGTH)

    class Meta:
        verbose_name = _('Keyword')
        verbose_name_plural = _('Keywords')
        ordering = (Lower('name'),)
        constraints = [models.UniqueConstraint(Lower('name'), name='unique_keyword_name_ci')]

    def __str__(self) -> str:
        return self.name

    @staticmethod
    def normalize(name: str) -> str:
        """``name`` as stored: spaces collapsed and trimmed."""
        return re.sub(r'\s+', ' ', name).strip()
