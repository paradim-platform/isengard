from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse

from apps.albums.services.study_search import MIN_QUERY_LENGTH, SEARCH_LIMIT, SearchFilters, is_searchable, search_studies, searchable_modalities


async def search_studies_view(request: HttpRequest) -> HttpResponse:
    """Studies of every album the user sees, by patient, description or accession number, modality and date. HTMX requests get the results only."""
    user = await request.auser()
    query = request.GET.get('q', '').strip()
    filters = SearchFilters.from_query(request.GET)
    hits, has_more = await search_studies(user, query, filters=filters)

    context = {
        'query': query,
        'filters': filters,
        'searchable': is_searchable(query, filters),
        'hits': hits,
        'has_more': has_more,
        'min_query_length': MIN_QUERY_LENGTH,
        'search_limit': SEARCH_LIMIT,
    }
    if request.headers.get('HX-Request'):
        return TemplateResponse(request, 'partials/search_results.html', context)
    context['modalities'] = await searchable_modalities(user)
    return TemplateResponse(request, 'search.html', context)
