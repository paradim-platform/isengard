"""The table of the 'viewer_launch' cache (settings.CACHES), created with the schema so that no deployment step can forget it."""

from django.core.management import call_command
from django.db import migrations


def create_cache_tables(apps, schema_editor):
    # Creates the table of every DatabaseCache of settings.CACHES that doesn't have one yet: here, 'viewer_launch'.
    call_command('createcachetable', database=schema_editor.connection.alias, verbosity=0)


class Migration(migrations.Migration):
    dependencies = []

    operations = [migrations.RunPython(create_cache_tables, migrations.RunPython.noop)]
