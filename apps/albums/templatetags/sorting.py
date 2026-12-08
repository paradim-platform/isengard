from django import template

from apps.albums.services.sorting import Sort

register = template.Library()


@register.inclusion_tag('partials/sortable_th.html', takes_context=True)
def sortable_th(context, label: str, key: str, sort: Sort, extra_class: str = '') -> dict:
    """A ``<th>`` whose link sorts the table by ``key``, keeping the other parameters of the query string (filters).

    ``extra_class`` is added to the ``<th>``, e.g. ``hidden sm:table-cell`` for a column folded into another on phones.
    """
    request = context['request']
    params = request.GET.copy()
    params['sort'] = str(sort.toggled_for(key))
    # A new sort starts the list over: a paginated table (infinite scroll) goes back to its first page.
    params.pop('page', None)
    active = key == sort.key
    return {
        'label': label,
        'url': f'{request.path}?{params.urlencode()}',
        'active': active,
        'descending': sort.descending,
        'aria_sort': ('descending' if sort.descending else 'ascending') if active else '',
        'extra_class': extra_class,
    }
