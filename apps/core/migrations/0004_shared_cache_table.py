"""The table of the 'shared' cache (settings.CACHES), created with the schema so that no deployment step can forget it."""

from django.core.management import call_command
from django.db import migrations


def create_cache_tables(apps, schema_editor):
    # Creates the table of every DatabaseCache of settings.CACHES that doesn't have one yet: here, 'shared'.
    call_command('createcachetable', database=schema_editor.connection.alias, verbosity=0)


def drop_shared_cache_table(apps, schema_editor):
    schema_editor.execute(f'DROP TABLE IF EXISTS {schema_editor.quote_name("isengard_shared_cache")}')


class Migration(migrations.Migration):
    dependencies = [
        ('core', '0003_trigram'),
    ]

    operations = [migrations.RunPython(create_cache_tables, drop_shared_cache_table)]
