from collections import defaultdict

from django.conf import settings
from django.db.models import Case, IntegerField, Prefetch, Value, When
from django.db.models.functions import Lower
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_safe

from apps.albums.forms.fields import steward_queryset
from apps.albums.models import AlbumMembership
from apps.albums.models.album import Album
from apps.albums.models.project import Project
from apps.albums.models.upload_job import UploadJob
from apps.albums.services.access import (
    ADMIN,
    albums_where,
    get_album_for,
    get_project_for,
    has_album_permission,
    is_project_admin,
    permission_flags,
    series_scope,
    visible_albums,
)
from apps.albums.services.album_counts import attach_counts
from apps.albums.services.favorites import favorite_album_ids, is_favorite
from apps.albums.services.project_stats import get_project_statistics
from apps.albums.services.sorting import Sort
from apps.albums.services.study_filters import (
    DEFAULT_PATIENT_SORT,
    DEFAULT_STUDY_SORT,
    PATIENT_SORT_KEYS,
    PATIENT_STUDY_SORT,
    STUDY_SORT_KEYS,
    StudyFilters,
    album_modalities,
    album_patient_rows,
    album_study_rows,
    album_study_selection,
    album_study_totals,
)


def _first_steward_name(album: Album) -> str:
    stewards = list(album.stewards.all())
    return (stewards[0].get_full_name() or stewards[0].get_username()).lower() if stewards else ''


# The rank of a curation level, for the sort: none, then the medals from bronze to gold.
CURATION_RANK = {state: rank for rank, state in enumerate(['', *Album.CurationState.values])}
# The columns of the albums table, by ``sort`` key. Category follows the business order (folder, acquisition, human, algorithm):
# the folders first among their siblings, as in a file explorer.
ALBUM_SORT_KEYS = {
    'name': lambda album: album.name.lower(),
    'category': lambda album: album.category_rank,
    # From none to gold: ascending, the most curated albums come last.
    'curation': lambda album: CURATION_RANK.get(album.curation_state, 0),
    'studies': lambda album: album.study_count,
    'series': lambda album: album.series_count,
    'modalities': lambda album: ', '.join(album.modalities),
    'sub_albums': lambda album: album.child_album_count,
    'updated': lambda album: album.last_update,
    'admin': _first_steward_name,
}
DEFAULT_ALBUM_SORT = Sort(key='category')
# The categories the statistics of the project page are filtered by: not Folder, whose albums hold no series of their own.
STATISTICS_CATEGORIES = [category for category in Album.Category.values if category != Album.Category.FOLDER]
# Rows of the album tree per page of the project page: the next pages are loaded as the list scrolls (infinite scroll).
ALBUM_PAGE_SIZE = 50


async def get_albums(user, project: Project, sort: Sort = DEFAULT_ALBUM_SORT) -> list[Album]:
    """The albums of ``project`` visible to ``user``, flattened depth-first with their tree ``level``.

    Runs a constant number of queries whatever the size of the tree: every visible album of the project
    is fetched at once, then its counters (``album_counts``), and the tree is rebuilt in Python from ``parent_id``. ``sort`` orders the siblings
    of each level: a sub-album always stays under its parent.
    """
    albums_queryset = (
        visible_albums(user)
        .filter(project=project)
        # Batches the stewards (= admins) displayed by the template, already
        # ordered for display, instead of one query per album.
        .prefetch_related(Prefetch('stewards', queryset=steward_queryset()), 'keywords')
        .annotate(
            category_rank=Case(
                When(category=Album.Category.FOLDER, then=Value(0)),
                When(category=Album.Category.ACQUISITION, then=Value(1)),
                When(category=Album.Category.HUMAN, then=Value(2)),
                When(category=Album.Category.ALGO, then=Value(3)),
                default=Value(4),
                output_field=IntegerField(),
            ),
        )
        # TODO: insert algo-version (descending) between category_rank and name.
        .order_by('category_rank', 'name')
    )

    # The counts in one grouped query over these albums (see album_counts): before the sort, which may use them.
    albums = await attach_counts([album async for album in albums_queryset], sub_albums=True)

    # Covers the whole project: only the rows of the visible albums are read below.
    modalities_queryset = Album.series.through.objects.filter(album__project=project).exclude(series__modality='').values('album_id', 'series__modality').distinct()

    modalities_by_album = defaultdict(set)

    async for row in modalities_queryset:
        modalities_by_album[row['album_id']].add(row['series__modality'])

    for album in albums:
        album.modalities = sorted(modalities_by_album[album.id])
        album.modalities_display = ', '.join(album.modalities) if album.modalities else '-'

    # Stable sort: ties keep the default order (category, then name).
    return _flatten_album_tree(sort.sorted(albums, ALBUM_SORT_KEYS))


def _flatten_album_tree(albums: list[Album], orphans_as_roots: bool = False) -> list[Album]:
    """Depth-first flattening of ``albums``, each child right after its parent, siblings kept in the given order.

    Only albums reachable from a root album are kept: a visible sub-album of a hidden parent is not shown, unless
    ``orphans_as_roots``, which makes an album whose parent is not in ``albums`` a root instead.
    """
    album_ids = {album.id for album in albums}
    children_by_parent_id: dict[int | None, list[Album]] = defaultdict(list)
    for album in albums:
        is_orphan = orphans_as_roots and album.parent_id not in album_ids
        children_by_parent_id[None if is_orphan else album.parent_id].append(album)

    flattened: list[Album] = []
    stack = [(album, 0) for album in reversed(children_by_parent_id[None])]
    while stack:
        album, level = stack.pop()
        album.level = level
        flattened.append(album)
        stack.extend((child, level + 1) for child in reversed(children_by_parent_id[album.id]))

    return flattened


def filter_album_tree(albums: list[Album], search: str, keyword: str = '') -> list[Album]:
    """The albums of the flattened tree ``albums`` whose name or description contains ``search``, case-insensitively, and
    that have the keyword ``keyword`` (FEAT-06, case-insensitive), with their ancestors, so that a matching sub-album keeps its
    place in the tree. Each album gets ``search_match``: whether it matches itself, rather than only leading to a match. An
    empty ``search`` and ``keyword`` keep every album. The albums' keywords must be prefetched.
    """
    needle = search.strip().casefold()
    wanted = keyword.strip().casefold()
    by_id = {album.id: album for album in albums}
    kept: set[int] = set()
    for album in albums:
        album.search_match = (not needle or needle in album.name.casefold() or needle in album.description.casefold()) and (
            not wanted or any(k.name.casefold() == wanted for k in album.keywords.all())
        )
        if album.search_match:
            node = album
            while node is not None and node.id not in kept:
                kept.add(node.id)
                node = by_id.get(node.parent_id)
    return [album for album in albums if album.id in kept]


def mark_album_branches(albums: list[Album]) -> None:
    """Gives each album of the flattened tree ``albums`` what the project page needs to fold its branches: ``tree_parent``,
    the ``album_id`` of its parent row (None for a root), and ``has_sub_albums``, whether rows of its sub-albums follow it.
    Computed on the whole (filtered) tree, not on a page, since a page may end right before the sub-albums of its last row.
    """
    album_ids = {album.id: album.album_id for album in albums}
    for index, album in enumerate(albums):
        album.tree_parent = album_ids.get(album.parent_id)
        album.has_sub_albums = index + 1 < len(albums) and albums[index + 1].level > album.level


async def list_project_albums(request: HttpRequest, project_id: int) -> HttpResponse:
    """The album tree of a project, filtered by name or description (``search``) and sorted by a column (``sort``).

    The page lists the first ``ALBUM_PAGE_SIZE`` rows of the tree; the last row requests the next page with HTMX when it
    scrolls into view (infinite scroll) and gets only its rows, like the album page. A page past the first is only served
    to HTMX. A page may start inside a branch of the tree: each row carries its own level.
    """
    user = await request.auser()
    project = await get_project_for(user, project_id)
    # 'all' (the default) counts the albums of every category.
    category = request.GET.get('category')
    if category not in STATISTICS_CATEGORIES:
        category = 'all'
    sort = Sort.from_query(request.GET.get('sort'), ALBUM_SORT_KEYS, DEFAULT_ALBUM_SORT)

    search = request.GET.get('search', '').strip()
    keyword = request.GET.get('keyword', '').strip()
    page = _page_number(request.GET.get('page')) if request.headers.get('HX-Request') else 1
    all_albums = await get_albums(user, project=project, sort=sort)
    albums = filter_album_tree(all_albums, search, keyword)
    mark_album_branches(albums)
    start = (page - 1) * ALBUM_PAGE_SIZE
    page_albums = albums[start : start + ALBUM_PAGE_SIZE]

    administered_album_ids = {pk async for pk in albums_where(user, ADMIN).filter(project=project).values_list('pk', flat=True)}
    # The settings page opens to whoever manages the settings or the members of the album (edit_album); its administrators
    # hold both.
    page_album_ids = [album.id for album in page_albums]
    settings_album_ids = set()
    for permission in (AlbumMembership.Permissions.CAN_MANAGE_SETTINGS, AlbumMembership.Permissions.CAN_MANAGE_MEMBERS):
        settings_album_ids |= {pk async for pk in albums_where(user, permission).filter(pk__in=page_album_ids).values_list('pk', flat=True)}

    starred_album_ids = await favorite_album_ids(user, project)

    for album in page_albums:
        album.user_can_edit = album.id in administered_album_ids
        album.user_can_open_settings = album.id in settings_album_ids
        album.is_favorite = album.id in starred_album_ids

    page_context = {'albums': page_albums, 'next_page_url': _page_url(request, page + 1) if start + ALBUM_PAGE_SIZE < len(albums) else None}
    if page > 1:
        return TemplateResponse(request, 'partials/album_page_rows.html', page_context)

    statistics = await get_project_statistics(project, user, None if category == 'all' else category)
    return TemplateResponse(
        request,
        'albums.html',
        {
            **page_context,
            'has_albums': bool(all_albums),
            'search': search,
            'keyword': keyword,
            'keyword_links': _keyword_links(request, all_albums, keyword),
            'project': project,
            'is_project_admin': await is_project_admin(user, project),
            'statistics': statistics,
            'category_choices': [('all', _('All')), *((value, label) for value, label in Album.Category.choices if value in STATISTICS_CATEGORIES)],
            'selected_category': category,
            'sort': sort,
        },
    )


# ``view`` of the album page's query string for the patient view (FEAT-07); the study view is the default.
PATIENT_VIEW = 'patients'


async def list_album_studies(request: HttpRequest, album_id: str) -> HttpResponse:
    """The studies of an album, its own series and those inherited from its parent albums, filtered by the query string (see ``StudyFilters``).

    The filter form and the refresh after an upload or a removal both re-request this page and swap ``#studies-list`` only.
    The page lists the first ``STUDY_PAGE_SIZE`` studies; the last row of the list requests the next page with HTMX when it
    scrolls into view (infinite scroll) and gets only its rows. A page past the first is only served to HTMX.

    With ``view=patients`` (FEAT-07), the same studies grouped by patient ID: one row per patient, ``PATIENT_PAGE_SIZE`` per
    page, whose studies ``album_patient_studies`` loads when it is expanded.
    """
    user = await request.auser()
    album = await get_album_for(user, album_id)

    filters = StudyFilters.from_query(request.GET)
    patient_view = request.GET.get('view') == PATIENT_VIEW
    page = _page_number(request.GET.get('page')) if request.headers.get('HX-Request') else 1
    # A sub-album also lists the series of its parent albums, unless only its own series are asked for.
    series = await series_scope(user, album, inherited=not filters.own_only)

    if patient_view:
        sort = Sort.from_query(request.GET.get('sort'), PATIENT_SORT_KEYS, DEFAULT_PATIENT_SORT)
        rows_page = await album_patient_rows(series, filters, sort, page)
    else:
        sort = Sort.from_query(request.GET.get('sort'), STUDY_SORT_KEYS, DEFAULT_STUDY_SORT)
        rows_page = await album_study_rows(series, filters, sort, page)
    # ``filters`` for every page: the links of a study row carry the own series filter.
    page_context = {
        'album': album,
        'filters': filters,
        'content': rows_page.rows,
        'next_page_url': _page_url(request, page + 1) if rows_page.has_next else None,
        'patient_view': patient_view,
    }
    if patient_view:
        # The IDs of a patient's rows are made of the page and its rank: a patient ID is any text.
        page_context |= {
            'page': page,
            'patient_studies_url': _patient_url(request, 'album_patient_studies', album),
            # The selection of a patient whose row does not carry its series (PatientRow.studies None), fetched when needed.
            'patient_selection_url': _patient_url(request, 'album_study_selection', album),
            # The eye icon of a patient: its listed studies together in the viewer, at most this many.
            'patient_viewer_url': _patient_url(request, 'open_patient_viewer', album),
            'viewer_max_studies': settings.EXTERNAL_VIEWER['MAX_STUDIES'],
        }
    if page > 1:
        return TemplateResponse(request, 'partials/patient_page_rows.html' if patient_view else 'partials/study_page_rows.html', page_context)

    totals = await album_study_totals(series, filters)
    context = {
        **page_context,
        'project_id': album.project.id,
        # Linked from the header when the user sees it: a hidden parent is not revealed.
        'parent_album': await visible_albums(user).filter(pk=album.parent_id).afirst() if album.parent_id else None,
        # The direct sub-albums the user sees, linked next to the parent: the way from a source to its results.
        'sub_albums': [sub_album async for sub_album in visible_albums(user).filter(parent=album).order_by(Lower('name'), 'pk')],
        'sort': sort,
        'study_count': totals.study_count,
        'series_count': totals.series_count,
        'patient_count': totals.patient_count,
        'patient_row_count': totals.patient_row_count,
        'view_links': _view_links(request),
        'first_date': totals.first_date,
        'last_date': totals.last_date,
        'is_favorite': await is_favorite(user, album),
        'album_modalities': await album_modalities(series),
        # Every sub-album, visible or not: they all show this album's series, so the remove confirmation warns about them.
        'sub_album_count': len(await album.adescendant_ids()),
        **await permission_flags(user, album),
        # The "Duplicate" button: a new album of the project, which only its stewards create.
        'is_project_admin': await is_project_admin(user, album.project),
    }
    if context['can_upload'] and not album.series_locked:
        context['upload_config'] = upload_client_config(album)
        # Uploads into this album that this page does not drive: a closed or reloaded page, or another tab.
        context['pending_uploads'] = [job async for job in UploadJob.objects.filter(album=album, user=user).order_by('created_at')]

    return TemplateResponse(request, 'album_studies.html', context)


@require_safe
async def album_study_selection_view(request: HttpRequest, album_id: str) -> JsonResponse:
    """Every study of the album page and its series, with the filters of the query string: the "select all" of the whole list.

    The same data the checkboxes of the rows carry, for the pages not loaded yet (see ``album_study_selection``), so the
    same access: whoever sees the album.
    """
    user = await request.auser()
    album = await get_album_for(user, album_id)

    filters = StudyFilters.from_query(request.GET)
    series = await series_scope(user, album, inherited=not filters.own_only)
    return JsonResponse({'studies': await album_study_selection(series, filters)})


@require_safe
async def album_patient_studies(request: HttpRequest, album_id: str) -> TemplateResponse:
    """The studies of one patient of the patient view (``patient``, exactly), latest first, with the filters of the page:
    loaded when the patient's row is expanded (FEAT-07). The rows of the study view without the patient columns (``nested``),
    ``STUDY_PAGE_SIZE`` at a time, the last one loading the next ones. The same access as the album page.
    """
    user = await request.auser()
    album = await get_album_for(user, album_id)

    filters = StudyFilters.from_query(request.GET)
    if filters.exact_patient_id is None:
        raise Http404('No patient given')
    series = await series_scope(user, album, inherited=not filters.own_only)
    page = _page_number(request.GET.get('page'))
    study_page = await album_study_rows(series, filters, PATIENT_STUDY_SORT, page)
    context = {
        'album': album,
        'filters': filters,
        'content': study_page.rows,
        'nested': True,
        'next_page_url': _page_url(request, page + 1) if study_page.has_next else None,
    }
    return TemplateResponse(request, 'partials/patient_studies.html' if page == 1 else 'partials/study_page_rows.html', context)


def upload_client_config(album: Album) -> dict:
    """What apps/albums/static/albums/upload.js needs (FEAT-01): its URLs, the batches' limits and its texts."""
    placeholder = '00000000-0000-0000-0000-000000000000'
    return {
        'uploadUrl': reverse('upload_dicom', args=[album.album_id]),
        'cancelUrl': reverse('cancel_upload', args=[album.album_id]),
        'progressUrl': reverse('upload_progress', args=[album.album_id, placeholder]),
        'finishUrl': reverse('upload_finish', args=[album.album_id, placeholder]),
        'batching': settings.UPLOAD_BATCHING,
        'batchFiles': settings.UPLOAD_BATCH_FILES,
        'batchBytes': settings.UPLOAD_BATCH_BYTES,
        'parallel': settings.UPLOAD_PARALLEL_BATCHES if settings.UPLOAD_BATCHING else 1,
        'maxFiles': settings.DATA_UPLOAD_MAX_NUMBER_FILES,
        'text': {
            'uploading': _('Uploading...'),
            'processing': _('Processing DICOMs...'),
            'tooManyFiles': _('Too many files ({count}). Maximum is {max}.'),
            'limitReached': _('Limit reached'),
            'close': _('Close'),
            'cancel': _('Cancel'),
            'cancelling': _('Cancelling...'),
            'cancelFailed': _('Cancel failed'),
        },
    }


def _keyword_links(request: HttpRequest, albums: list[Album], selected: str) -> list[dict]:
    """The keywords of the albums the user sees in the project, each a link that filters the tree on it (or, for the selected
    one, that clears the filter), keeping the other parameters. Sorted case-insensitively."""
    names = {keyword.name.casefold(): keyword.name for album in albums for keyword in album.keywords.all()}
    links = []
    for folded, name in sorted(names.items()):
        params = request.GET.copy()
        params.pop('page', None)
        active = folded == selected.casefold()
        if active:
            params.pop('keyword', None)
        else:
            params['keyword'] = name
        links.append({'name': name, 'url': f'{request.path}?{params.urlencode()}', 'active': active})
    return links


def _page_number(value: str | None) -> int:
    """An invalid page falls back to the first one rather than being rejected, like the filters."""
    try:
        return max(int(value or 1), 1)
    except ValueError:
        return 1


def _view_links(request: HttpRequest) -> dict[str, str]:
    """The URLs of the album page in each view (``studies``, ``patients``), keeping the filters of ``request`` and its sort
    when the other view has the column, back to the first page."""
    links = {}
    for view, sort_keys in (('studies', STUDY_SORT_KEYS), (PATIENT_VIEW, PATIENT_SORT_KEYS)):
        params = request.GET.copy()
        for name in ('page', 'view'):
            params.pop(name, None)
        if params.get('sort', '').removeprefix('-') not in sort_keys:
            params.pop('sort', None)
        if view == PATIENT_VIEW:
            params['view'] = PATIENT_VIEW
        links[view] = f'{request.path}?{params.urlencode()}' if params else request.path
    return links


def _patient_url(request: HttpRequest, route: str, album: Album) -> str:
    """The start of the URL of ``route`` for a patient of the patient view (its studies, its selection, its viewer), with the filters of
    ``request``: each row appends ``patient=<its ID>`` to it."""
    params = request.GET.copy()
    for name in ('page', 'sort', 'view', 'patient'):
        params.pop(name, None)
    url = reverse(route, args=[album.album_id])
    return f'{url}?{params.urlencode()}&' if params else f'{url}?'


def _page_url(request: HttpRequest, page: int) -> str:
    """The URL of ``page`` of the list, with the filters and the sort of ``request``."""
    params = request.GET.copy()
    params['page'] = str(page)
    return f'{request.path}?{params.urlencode()}'


async def get_copy_destination_tree(user, source: Album) -> list[Album]:
    """The albums ``user`` can copy series of ``source`` to, as a tree, so that each sub-album is shown under its parents.

    The destinations are the albums of ``source``'s project the user can upload to (those ``copy_data_to_album`` accepts),
    other than ``source``: a copy never takes data out of its project (``series_copy``). Their ancestors the user sees come
    with them to show where they sit, but are not destinations unless they are themselves. Flattened depth-first; each album
    gets its tree ``level`` and ``is_destination``. A destination under a hidden parent becomes a root: the parent is not
    revealed. Two queries whatever the number of albums.
    """
    destinations = albums_where(user, AlbumMembership.Permissions.CAN_UPLOAD).filter(project_id=source.project_id).exclude(pk=source.pk)
    destination_ids = {pk async for pk in destinations.values_list('pk', flat=True)}
    candidates = visible_albums(user).filter(project_id=source.project_id).order_by(Lower('name'), 'pk') if destination_ids else visible_albums(user).none()
    album_by_id = {album.id: album async for album in candidates}

    kept: set[int] = set()
    for destination_id in destination_ids:
        node = album_by_id.get(destination_id)
        while node is not None and node.id not in kept:
            kept.add(node.id)
            node = album_by_id.get(node.parent_id)

    albums = [album for album in album_by_id.values() if album.id in kept]
    for album in albums:
        album.is_destination = album.id in destination_ids
    return _flatten_album_tree(albums, orphans_as_roots=True)


async def get_copy_destination_albums(request: HttpRequest, project_id: int, album_id: str) -> TemplateResponse:
    user = await request.auser()
    album_main = await get_album_for(user, album_id)

    if not await has_album_permission(user, album_main, AlbumMembership.Permissions.CAN_COPY_DATA):
        return TemplateResponse(
            request,
            'partials/select_album_list_to_copy_data.html',
            context={
                'main_album': album_main,
                'project_id': project_id,
                'albums': [],
                'is_finished_loading': True,
                'can_copy': False,
            },
        )

    albums = await get_copy_destination_tree(user, album_main)
    return TemplateResponse(
        request,
        'partials/select_album_list_to_copy_data.html',
        context={
            'main_album': album_main,
            'albums': albums,
            'is_finished_loading': True,
            'can_copy': True,
        },
    )
