from django.db import models
from django.utils.translation import gettext_lazy as _


class Study(models.Model):
    orthanc_id = models.CharField(max_length=255, unique=True)

    uid = models.CharField(max_length=255, unique=True)
    accession_number = models.CharField(max_length=255, blank=True)
    date = models.DateField(blank=True, null=True)
    time = models.TimeField(blank=True, null=True)
    description = models.CharField(max_length=255, blank=True)

    patient_id = models.CharField(max_length=255, blank=True)
    patient_name = models.CharField(max_length=255, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _('Study')
        verbose_name_plural = _('Studies')
        # Created CONCURRENTLY on PostgreSQL (migration core 0002). The contains searches use the trigram indexes of migration
        # 0003, PostgreSQL only, which are not in the model state. No index on the order of the lists (patient_id, -date, pk)
        # nor on their sorts (Lower(...)): with a LIMIT, PostgreSQL then walks the whole index for an album whose patients
        # sort last (measured 34 -> 385 ms for 3,000 studies among 108,000), see docs/roadmap-2026-11-analyse-optimisations.md, DB-01.
        indexes = [
            # The date filters of the lists and of the search, and the first and last dates of the totals.
            models.Index(fields=['date'], name='study_date_idx'),
        ]

    def __str__(self) -> str:
        return self.uid

    def __eq__(self, other) -> bool:
        if not isinstance(other, Study):
            return False
        return self.uid == other.uid

    def __hash__(self):
        return hash(self.uid)
