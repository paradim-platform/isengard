from django.db.models import Count, Exists, F, OuterRef, QuerySet
from django.db.models.functions import Coalesce, Greatest, Lower

from apps.albums.services.access import visible_projects
from apps.albums.services.sorting import Sort

# The columns of the projects table, by ``sort`` key.
SORT_FIELDS = {
    'name': Lower('name'),
    'description': Lower('description'),
    'albums': F('album_count'),
    'visibility': F('public'),
    # The last change of the project's settings or of its albums' series (Project.last_update).
    'updated': Greatest('updated_at', Coalesce('last_activity_at', 'updated_at')),
}
DEFAULT_SORT = Sort(key='name')


def filtered_projects(*, user, search: str = '', visibility: str = '', sort: Sort = DEFAULT_SORT) -> QuerySet:
    """Builds the filtered and sorted QuerySet of projects."""
    queryset = visible_projects(user).annotate(
        album_count=Count('albums', distinct=True),
        is_steward=Exists(user.stewarded_projects.filter(pk=OuterRef('pk'))),
    )

    if search:
        queryset = queryset.filter(name__icontains=search)

    if visibility == 'public':
        queryset = queryset.filter(public=True)
    elif visibility == 'private':
        queryset = queryset.filter(public=False)

    field = SORT_FIELDS[sort.key]
    # Ties are broken by name, always ascending.
    return queryset.order_by(field.desc() if sort.descending else field.asc(), Lower('name'), 'pk')
