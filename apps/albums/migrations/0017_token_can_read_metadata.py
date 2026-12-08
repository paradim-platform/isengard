from django.db import migrations, models


class Migration(migrations.Migration):
    """Token.can_read_metadata, metadata read access: QIDO-RS and the WADO-RS .../metadata resources only. False for the
    existing tokens: can_read includes it (Token.reads_metadata)."""

    dependencies = [
        ('albums', '0016_album_membership_can_access_metadata'),
    ]

    operations = [
        migrations.AddField(
            model_name='token',
            name='can_read_metadata',
            field=models.BooleanField(default=False),
        ),
    ]
