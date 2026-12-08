"""Web UI views for personal API token management (/profile/tokens/), laid out like the DICOMweb tokens of an album
(views/albums/tokens.py, views/albums/create.py): a sortable list, its "Show invalid tokens" switch, and a creation page."""

from http import HTTPStatus

from asgiref.sync import sync_to_async
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.shortcuts import aget_object_or_404, redirect
from django.template.loader import render_to_string
from django.template.response import TemplateResponse

from apps.albums.forms.errors import form_errors_html
from apps.albums.forms.user_token import UserTokenForm
from apps.albums.models.token import BaseToken
from apps.albums.models.user_token import UserToken
from apps.albums.services.api_endpoints import rest_api_docs_path, rest_api_url
from apps.albums.services.sorting import Sort

# The columns of the token table, by ``sort`` key.
USER_TOKEN_SORT_KEYS = {
    'status': lambda token: list(BaseToken.State).index(token.state),
    'name': lambda token: token.name.lower(),
    'expiration': lambda token: token.expiration_date,
    'created': lambda token: token.created_at,
    # A token never used comes first in the ascending order.
    'last_used': lambda token: (token.last_used is not None, token.last_used or token.created_at),
}
DEFAULT_USER_TOKEN_SORT = Sort(key='created', descending=True)


async def profile_tokens(request: HttpRequest) -> HttpResponse:
    """The URL of the REST API and the user's personal tokens: the valid ones, or all of them with ``show_inactive``.

    Personal tokens are never deleted, only revoked: a deleted one would take with it the name the album tokens it created
    through the REST API show their administrators ("via <token>", ``Token.issued_through``).
    """
    if request.method != 'GET':
        return HttpResponseNotAllowed(['GET'])

    user = await request.auser()
    show_inactive = request.GET.get('show_inactive') == 'true'
    sort = Sort.from_query(request.GET.get('sort'), USER_TOKEN_SORT_KEYS, DEFAULT_USER_TOKEN_SORT)
    tokens = UserToken.objects.filter(user=user).order_by('-created_at')
    if not show_inactive:
        tokens = tokens.valid()

    context = {
        'tokens': sort.sorted([token async for token in tokens], USER_TOKEN_SORT_KEYS),
        'show_inactive': show_inactive,
        'sort': sort,
    }

    # HTMX requests (HX-Request header: the switch, a sorted header) only get the rows.
    if request.headers.get('HX-Request'):
        return TemplateResponse(request, 'partials/user_token_rows.html', context)

    context |= {'api_url': rest_api_url(request), 'api_docs_url': rest_api_docs_path()}
    return TemplateResponse(request, 'profile_tokens.html', context)


async def create_profile_token(request: HttpRequest) -> HttpResponse:
    """The creation page of a personal token. Its form posts through HTMX: the answer is the dialog showing the raw token once,
    or the errors of the form (400)."""
    user = await request.auser()

    if request.method == 'POST':
        form = UserTokenForm(request.POST)
        if not await sync_to_async(form.is_valid)():
            return HttpResponse(form_errors_html(form), status=HTTPStatus.BAD_REQUEST)

        token, raw = await UserToken.acreate_token(
            user=user,
            name=form.cleaned_data['name'],
            description=form.cleaned_data['description'],
            expiration_date=form.cleaned_data['expiration_date'],
        )
        dialog_html = render_to_string(
            'partials/create_user_token_dialogue.html',
            {'token': token, 'unhashed_token': raw, 'api_url': rest_api_url(request)},
        )
        return HttpResponse(dialog_html)

    if request.method == 'GET':
        return TemplateResponse(request, 'create_profile_token.html', {'form': UserTokenForm()})

    return HttpResponseNotAllowed(['GET', 'POST'])


async def revoke_profile_token(request: HttpRequest, token_id: int) -> HttpResponse:
    """Revoke (soft-delete) a personal API token owned by the authenticated user."""
    if request.method != 'POST':
        return HttpResponseNotAllowed(['POST'])

    user = await request.auser()
    token = await aget_object_or_404(UserToken, id=token_id, user=user)
    token.status = UserToken.Status.REVOKED
    await token.asave(update_fields=['status'])
    return redirect('profile_tokens')
