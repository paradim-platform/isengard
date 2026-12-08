# DB-03 of docs/roadmap-2026-11-analyse-optimisations.md: when the series of an album, or of a project's albums, last changed.
# NULL until the next write: the pages then show updated_at (Album.last_update, Project.last_update).

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('albums', '0010_album_membership_can_export'),
    ]

    operations = [
        migrations.AddField(
            model_name='album',
            name='last_ingestion_at',
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name='project',
            name='last_activity_at',
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
    ]
