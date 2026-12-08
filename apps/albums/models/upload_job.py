import uuid

from django.conf import settings
from django.db import models

from apps.core.models.series import Series

from .album import Album


class UploadJob(models.Model):
    """The progress of one web upload, shared by its batches (FEAT-01): the browser sends the files chosen in several requests,
    a few at once, all with the same ``upload_id``, then asks for the report (``upload_finish``), which deletes the job.

    A job left behind (the page closed, the pod replaced) keeps what its batches stored; the album page offers to keep it or
    to cancel it, and the admin deletes those older than a day. Local to Isengard: nothing in Orthanc.
    """

    class Status(models.TextChoices):
        UPLOADING = 'uploading'
        PROCESSING = 'processing'
        CANCELLED = 'cancelled'

    upload_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    album = models.ForeignKey(Album, on_delete=models.CASCADE, related_name='upload_jobs')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    cancelled = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.UPLOADING)
    # Files (ZIP members counted one by one) of the batches received so far, and those ingested, stored or not.
    total_files = models.PositiveIntegerField(default=0)
    processed_files = models.PositiveIntegerField(default=0)
    success_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    # The first failures, [{"name", "error"}], for the report: their count is ``failed_count``.
    errors = models.JSONField(default=list, blank=True)
    batches_total = models.PositiveIntegerField(default=0)
    batches_done = models.PositiveIntegerField(default=0)
    # The series this upload linked to the album for the first time: what cancelling it unlinks (local only, never in Orthanc).
    added_series = models.ManyToManyField(Series, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    # Failures kept for the report; the others are only counted.
    MAX_ERRORS = 100

    def __str__(self) -> str:
        return f'Upload {self.upload_id} ({self.status})'
