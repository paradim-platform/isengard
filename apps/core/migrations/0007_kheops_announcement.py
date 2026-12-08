"""Formerly the announcement of the move from Kheops to Isengard, specific to the PARADIM platform. It creates nothing in this
release: a new installation starts without announcements. Kept so that the migration graph, and the databases that applied it,
stay the same."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0006_announcement'),
    ]

    operations = [migrations.RunPython(migrations.RunPython.noop, migrations.RunPython.noop)]
