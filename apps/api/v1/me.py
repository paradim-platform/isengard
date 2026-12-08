"""The user of the token of the call, and that token: what an integration checks before acting for its user."""

from ninja import Router
from oauth2_provider.models import AccessToken

from apps.api.auth import SCOPE_READ, required_token, token_user
from apps.api.v1.schemas import MeOut, TokenInfoOut

router = Router(tags=['Me'])


@router.get('/', response={200: MeOut}, summary='The user of the token')
async def get_me(request):
    """Return the user the token acts for, and the token: a personal token, or the access token of an application with its
    scopes. Projects and albums are listed by ``/projects/`` and ``/albums/``, with the caller's permissions as filters."""
    token = required_token(request, SCOPE_READ)
    user = token_user(request)
    if isinstance(token, AccessToken):
        info = TokenInfoOut(kind='application', name=token.application.name if token.application else '', scopes=sorted(token.scope.split()), expires_at=token.expires)
    else:
        info = TokenInfoOut(kind='personal', name=token.name, scopes=None, expires_at=token.expiration_date)
    return MeOut(
        id=user.pk,
        username=user.get_username(),
        email=user.email,
        first_name=user.first_name,
        last_name=user.last_name,
        is_superuser=user.is_superuser,
        token=info,
    )
