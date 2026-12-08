from django.db import models
from django.utils.translation import gettext_lazy as _

from .study import Study


class Series(models.Model):
    orthanc_id = models.CharField(max_length=255, unique=True)

    uid = models.CharField(max_length=255, unique=True)
    date = models.DateField(blank=True, null=True)
    time = models.TimeField(blank=True, null=True)
    description = models.CharField(max_length=255, blank=True)
    modality = models.CharField(max_length=10)

    # No index of its own: series_study_modality_idx starts with study_id and serves every lookup by study.
    study = models.ForeignKey(Study, on_delete=models.CASCADE, db_index=False)

    # Counters of the series' instances in Orthanc, as known to Isengard (DB-03): a cache, never the source of truth. Each instance an
    # ingestion stores adds to them (apps.core.services.counters); a reconciliation (``check_orthanc_sync --reconcile``, or a page
    # that had to ask Orthanc) sets them to what Orthanc says and stamps ``counters_synced_at``. Until that first reconciliation
    # (``counters_synced_at`` None) they may miss instances stored outside of Isengard: readers ask Orthanc instead.
    instance_count = models.PositiveIntegerField(default=0, editable=False)
    # The bytes of the DICOM files (Orthanc's DicomDiskSize).
    size_bytes = models.PositiveBigIntegerField(default=0, editable=False)
    last_instance_at = models.DateTimeField(null=True, blank=True, editable=False)
    counters_synced_at = models.DateTimeField(null=True, blank=True, editable=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _('Series')
        verbose_name_plural = _('Series')
        indexes = [
            # The series of a study, and those of one modality: the rows and modalities of the study lists.
            models.Index(fields=['study', 'modality'], name='series_study_modality_idx'),
            # The modality chips and the statistics, over a whole album or project.
            models.Index(fields=['modality'], name='series_modality_idx'),
            # The series the nightly reconciliation checks first: never, then the oldest.
            models.Index(fields=['counters_synced_at'], name='series_counters_synced_idx'),
        ]

    def __str__(self) -> str:
        return self.uid

    def save(self, *args, **kwargs):
        self.modality = (self.modality or '').strip()
        super().save(*args, **kwargs)
