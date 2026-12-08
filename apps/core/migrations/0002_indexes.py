# DB-01 of docs/roadmap-2026-11-analyse-optimisations.md: the indexes of the study lists and of the modality aggregates.

import django.db.models.deletion
from django.db import migrations, models

from apps.core.migration_operations import AddIndexConcurrentlyOnPostgres, analyze_on_postgres


class Migration(migrations.Migration):
    # CREATE INDEX CONCURRENTLY cannot run in a transaction: the tables stay writable while the indexes build.
    atomic = False

    dependencies = [
        ('core', '0001_initial'),
    ]

    operations = [
        AddIndexConcurrentlyOnPostgres(
            model_name='series',
            index=models.Index(fields=['study', 'modality'], name='series_study_modality_idx'),
        ),
        # Only once the index above exists, which starts with study_id: lookups by study never lack an index.
        migrations.AlterField(
            model_name='series',
            name='study',
            field=models.ForeignKey(db_index=False, on_delete=django.db.models.deletion.CASCADE, to='core.study'),
        ),
        AddIndexConcurrentlyOnPostgres(
            model_name='series',
            index=models.Index(fields=['modality'], name='series_modality_idx'),
        ),
        AddIndexConcurrentlyOnPostgres(
            model_name='study',
            index=models.Index(fields=['date'], name='study_date_idx'),
        ),
        migrations.RunPython(analyze_on_postgres('core_study', 'core_series'), migrations.RunPython.noop, elidable=True),
    ]
