"""The DICOMweb tokens the user created, whatever their album (/profile/dicomweb-tokens/): where each points to, what it may
do, and its revocation. Laid out like the personal tokens (views/profile/tokens.py) and the tokens of an album
(views/albums/tokens.py), which this page gathers across albums for their creator."""

from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import aget_object_or_404, redirect
from django.template.response import TemplateResponse

from apps.albums.models.token import Token
from apps.albums.services.access import visible_albums
from apps.albums.services.api_endpoints import dicomweb_url
from apps.albums.services.sorting import Sort
from apps.albums.services.tokens import revoke_album_token
from apps.albums.views.albums.tokens import TOKEN_SORT_KEYS

# The columns of the album tokens, and the album each points to.
DICOMWEB_TOKEN_SORT_KEYS = TOKEN_SORT_KEYS | {'album': lambda token: (token.album.project.name.lower(), token.album.name.lower())}
DEFAULT_DICOMWEB_TOKEN_SORT = Sort(key='created', descending=True)


def _tokens_of(user):
    return Token.objects.filter(created_by=user).select_related('album', 'album__project', 'album__parent', 'study', 'issued_via', 'issued_through')


async def profile_dicomweb_tokens(request: HttpRequest) -> HttpResponse:
    """The DICOMweb tokens ``user`` created: the active ones (``active_only``, the default), or all of them.

    Every token the user created is listed, even on an album they no longer see: they hold it and may revoke it. Its album
    is named, not opened: a token never shows more than its creator could see when they created it.
    """
    if request.method != 'GET':
        return HttpResponseNotAllowed(['GET'])

    user = await request.auser()
    active_only = request.GET.get('active_only') != 'false'
    sort = Sort.from_query(request.GET.get('sort'), DICOMWEB_TOKEN_SORT_KEYS, DEFAULT_DICOMWEB_TOKEN_SORT)
    tokens = _tokens_of(user).order_by('-created_at', '-id')
    if active_only:
        tokens = tokens.valid()

    tokens = [token async for token in tokens]
    # The name of a parent album is shown only to who sees it, as on the album page.
    parent_ids = {token.album.parent_id for token in tokens if token.album.parent_id}
    visible_parent_ids = {pk async for pk in visible_albums(user).filter(pk__in=parent_ids).values_list('pk', flat=True)} if parent_ids else set()
    for token in tokens:
        token.parent_visible = token.album.parent_id in visible_parent_ids

    context = {
        'tokens': sort.sorted(tokens, DICOMWEB_TOKEN_SORT_KEYS),
        'active_only': active_only,
        'sort': sort,
    }

    # HTMX requests (HX-Request header: the switch, a sorted header) only get the rows.
    if request.headers.get('HX-Request'):
        return TemplateResponse(request, 'partials/profile_dicomweb_token_rows.html', context)

    context['dicomweb_url'] = dicomweb_url(request)
    return TemplateResponse(request, 'profile_dicomweb_tokens.html', context)


async def revoke_profile_dicomweb_token(request: HttpRequest, token_id: int) -> HttpResponse:
    """Revoke a DICOMweb token the user created: it stops authenticating at once. Never deleted here (the album's token
    page deletes the invalid ones, for its administrators). Tokens exist only in Isengard: nothing changes in Orthanc."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])

    user = await request.auser()
    # Looked up among the user's own tokens: someone else's token is a 404 and is never touched.
    token = await aget_object_or_404(Token.objects.filter(created_by=user), id=token_id)
    await revoke_album_token(token)
    return redirect('profile_dicomweb_tokens')
