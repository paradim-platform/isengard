# DB-03 of docs/roadmap-2026-11-analyse-optimisations.md: the counters of a series' instances, as known to Isengard.
#
# Added at 0 and never reconciled (counters_synced_at NULL): the pages keep asking Orthanc for these series until
# ``manage.py check_orthanc_sync --reconcile --all`` (once, after the deployment) or a page that asked Orthanc fills them.
# On PostgreSQL 11+ a column with a constant default is added without rewriting the table.

from django.db import migrations, models

from apps.core.migration_operations import AddIndexConcurrentlyOnPostgres


class Migration(migrations.Migration):
    # CREATE INDEX CONCURRENTLY cannot run in a transaction.
    atomic = False

    dependencies = [
        ('core', '0004_shared_cache_table'),
    ]

    operations = [
        migrations.AddField(
            model_name='series',
            name='counters_synced_at',
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name='series',
            name='instance_count',
            field=models.PositiveIntegerField(default=0, editable=False),
        ),
        migrations.AddField(
            model_name='series',
            name='last_instance_at',
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name='series',
            name='size_bytes',
            field=models.PositiveBigIntegerField(default=0, editable=False),
        ),
        AddIndexConcurrentlyOnPostgres(
            model_name='series',
            index=models.Index(fields=['counters_synced_at'], name='series_counters_synced_idx'),
        ),
    ]
