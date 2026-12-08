# DB-05 of docs/roadmap-2026-11-analyse-optimisations.md: the materialized path of the albums (Album.path), the ids of their
# ancestors, root first. Filled here for the existing albums, then set by Album.save() at the creation of a sub-album.

from django.db import migrations, models

# The format of apps.albums.models.album (PATH_SEGMENT_WIDTH, PATH_SEPARATOR, PATH_MAX_LENGTH), frozen here as migrations must be.
PATH_MAX_LENGTH = 255


def path_segment(album_pk: int) -> str:
    return f'{album_pk:010d}.'


def fill_paths(apps, schema_editor):
    """Root albums keep the empty path; each sub-album gets its parent's path and its parent's segment. The albums table holds
    hundreds of rows: read at once, the paths computed in Python (the parent is never changed, so there is no cycle; the
    guard only protects against a shell edit), written in one bulk update."""
    Album = apps.get_model('albums', 'Album')
    parents = dict(Album.objects.values_list('pk', 'parent_id'))
    paths: dict[int, str] = {}

    def path_of(pk: int, seen: frozenset = frozenset()) -> str:
        if pk not in paths:
            parent_id = parents[pk]
            if parent_id is None or parent_id in seen:
                paths[pk] = ''
            else:
                paths[pk] = path_of(parent_id, seen | {pk}) + path_segment(parent_id)
        return paths[pk]

    albums = [Album(pk=pk, path=path_of(pk)) for pk, parent_id in parents.items() if parent_id is not None]
    too_deep = [album.pk for album in albums if len(album.path) > PATH_MAX_LENGTH]
    if too_deep:
        raise RuntimeError(f'Albums with too many levels of parent albums: {too_deep}')
    Album.objects.bulk_update(albums, ['path'], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [
        ('albums', '0011_activity_dates'),
    ]

    operations = [
        migrations.AddField(
            model_name='album',
            name='path',
            field=models.CharField(blank=True, db_index=True, default='', editable=False, max_length=255),
        ),
        # Reversing drops the column: nothing to undo.
        migrations.RunPython(fill_paths, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='album',
            constraint=models.CheckConstraint(
                condition=models.Q(models.Q(('parent__isnull', True), ('path', '')), models.Q(('parent__isnull', False), models.Q(('path', ''), _negated=True)), _connector='OR'),
                name='album_path_iff_sub_album',
            ),
        ),
    ]
