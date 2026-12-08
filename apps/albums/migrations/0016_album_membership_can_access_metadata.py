from django.db import migrations, models


class Migration(migrations.Migration):
    """can_access_metadata, read the DICOM metadata of the album's studies. Nothing to fill in: can_download implies it
    (AlbumMembership.IMPLIED_PERMISSIONS), and the flag is the member's own value."""

    dependencies = [
        ('albums', '0015_album_folder_category'),
    ]

    operations = [
        migrations.AddField(
            model_name='albummembership',
            name='can_access_metadata',
            field=models.BooleanField(default=False),
        ),
    ]
