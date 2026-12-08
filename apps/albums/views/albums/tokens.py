from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import aget_object_or_404, redirect
from django.template.response import TemplateResponse

from apps.albums.models.album_membership import AlbumMembership
from apps.albums.models.token import Token
from apps.albums.services.access import get_album_for
from apps.albums.services.api_endpoints import dicomweb_url
from apps.albums.services.sorting import Sort
from apps.albums.services.tokens import revoke_album_token

# The columns of the token table, by ``sort`` key.
TOKEN_SORT_KEYS = {
    'status': lambda token: list(Token.State).index(token.state),
    'description': lambda token: token.description.lower(),
    'expiration': lambda token: token.expiration_date,
    'created': lambda token: token.created_at,
    # A token never used comes first in the ascending order.
    'last_used': lambda token: (token.last_used is not None, token.last_used or token.created_at),
    # Metadata, read, then write, then both.
    'permission': lambda token: (token.reads_metadata + token.can_write, token.can_write, token.can_read),
}
DEFAULT_TOKEN_SORT = Sort(key='created', descending=True)


async def tokens(request: HttpRequest, album_id: str, token_id: int | None = None) -> HttpResponse:
    user = await request.auser()
    album = await get_album_for(user, album_id, AlbumMembership.Permissions.CAN_CREATE_TOKEN)

    if request.method == 'GET':
        show_inactive = request.GET.get('show_inactive') == 'true'
        sort = Sort.from_query(request.GET.get('sort'), TOKEN_SORT_KEYS, DEFAULT_TOKEN_SORT)
        tokens_query_set = album.tokens.select_related('album', 'created_by', 'issued_via', 'issued_through').order_by('-created_at')

        if not show_inactive:
            tokens_query_set = tokens_query_set.valid()

        context = {
            'album': album,
            'tokens': sort.sorted([token async for token in tokens_query_set], TOKEN_SORT_KEYS),
            'show_inactive': show_inactive,
            'sort': sort,
        }

        # HTMX requests (HX-Request header) only get the rows.
        if request.headers.get('HX-Request'):
            return TemplateResponse(request, 'partials/token_rows.html', context)

        # The URL a DICOMweb client is given with a token of the album, shown above the list to be copied.
        context['dicomweb_url'] = dicomweb_url(request)

    elif request.method == 'POST':
        if token_id is None:
            return HttpResponseNotAllowed(['GET'])

        # Looked up within the album of the URL: a token of another album is a 404 and is never touched.
        # Tokens exist only in Isengard (not in Orthanc), so revoking or deleting one is a local operation.
        token = await aget_object_or_404(album.tokens.all(), id=token_id)

        if token.is_valid_token:
            await revoke_album_token(token)
        else:
            await token.adelete()

        return redirect('album_tokens', album_id=album_id)

    else:
        return HttpResponseNotAllowed(['GET', 'POST'])

    return TemplateResponse(request, 'tokens.html', context)
