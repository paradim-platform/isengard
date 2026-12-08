"""The JWT that lets the external viewer read one album over DICOMweb (apps.external_viewer.auth), for settings.EXTERNAL_VIEWER['JWT_TTL'].

Isengard both issues and verifies it: HS256, with settings.EXTERNAL_VIEWER['JWT_SECRET'] or, by default, a key derived from
SECRET_KEY (never SECRET_KEY itself). Payload:

    iss      settings.EXTERNAL_VIEWER['PUBLIC_URL']
    aud      <iss>/dicomweb
    sub      the user who launched the viewer: every request checks they still see the album
    iat, exp issued at, expires at (Unix timestamps)
    jti      a random ID, unique to each token
    context  {"collection_id": <album slug>}, plus "study_uid": <StudyInstanceUID> when the token reads one study of the album
             only (the eye icon of a study, a click on a series), or "study_uids": [<StudyInstanceUID>, …] when it reads
             several studies only (the eye icon of a patient of the patient view), the current one first. Never both, never
             empty. Both are also the launch context a viewer reads when its URL has no StudyInstanceUIDs (OxideViewer does).
    scope    space-separated, as an OAuth 2.0 access token (RFC 9068): "dicomweb.read", plus "dicomweb.write" (STOW-RS)
             when the user could upload to the album at launch. Every write checks again that they still can.
    name     the user's full name, or their username without one: who the external viewer shows as signed in
    given_name, family_name, email
             as the OpenID Connect standard claims, left out when the user has none. Shown by the viewer, never checked.

A stateless token cannot be revoked: removing the user from the album, or deactivating them, is what cuts it off.
"""

import uuid
from collections.abc import Iterable, Sequence

import jwt
from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser
from django.utils import timezone
from django.utils.crypto import salted_hmac

from apps.albums.models import Album

ALGORITHM = 'HS256'
REQUIRED_CLAIMS = ['iss', 'aud', 'sub', 'iat', 'exp', 'jti', 'context', 'scope']
SCOPE_READ = 'dicomweb.read'
SCOPE_WRITE = 'dicomweb.write'
# Clock difference tolerated between the pods that issue and verify the token.
LEEWAY_SECONDS = 10


def issuer() -> str:
    return settings.EXTERNAL_VIEWER['PUBLIC_URL'].rstrip('/')


def audience() -> str:
    return f'{issuer()}/dicomweb'


def _signing_key() -> str:
    return settings.EXTERNAL_VIEWER['JWT_SECRET'] or salted_hmac('apps.external_viewer.tokens', 'jwt-signing-key', algorithm='sha256').hexdigest()


def mint_viewer_jwt(user: AbstractBaseUser, album: Album, scopes: Iterable[str], study_uids: Sequence[str] = ()) -> str:
    """The JWT of ``user`` on ``album``: the whole album or, with ``study_uids``, those studies only (``study_uid`` for one,
    as the tokens of the eye icon of a study always said)."""
    now = int(timezone.now().timestamp())
    context = {'collection_id': album.album_id}
    if len(study_uids) == 1:
        context['study_uid'] = study_uids[0]
    elif study_uids:
        context['study_uids'] = list(study_uids)
    payload = {
        'iss': issuer(),
        'aud': audience(),
        'sub': str(user.pk),
        'iat': now,
        'exp': now + int(settings.EXTERNAL_VIEWER['JWT_TTL'].total_seconds()),
        'jti': uuid.uuid4().hex,
        'context': context,
        'scope': ' '.join(scopes),
        **_identity_claims(user),
    }
    return jwt.encode(payload, _signing_key(), algorithm=ALGORITHM)


def _identity_claims(user: AbstractBaseUser) -> dict:
    # As OpenID Connect asks, a claim the user has no value for is left out rather than sent empty.
    claims = {'name': user.get_full_name() or user.get_username()}
    for claim, value in (('given_name', user.first_name), ('family_name', user.last_name), ('email', user.email)):
        if value:
            claims[claim] = value
    return claims


def decode_viewer_jwt(raw: str) -> dict:
    """The claims of ``raw``, once its signature, algorithm, expiration, issuer, audience and claims are checked.

    Raises a ``jwt.InvalidTokenError`` (``jwt.ExpiredSignatureError`` once expired) otherwise.
    """
    claims = jwt.decode(
        raw,
        _signing_key(),
        # Pinned: a token signed with another algorithm, "none" included, is refused.
        algorithms=[ALGORITHM],
        audience=audience(),
        issuer=issuer(),
        leeway=LEEWAY_SECONDS,
        options={'require': REQUIRED_CLAIMS},
    )
    context = claims['context']
    if not isinstance(context, dict) or not isinstance(context.get('collection_id'), str):
        raise jwt.InvalidTokenError('The context claim has no collection_id')
    # An empty study must not read as "no narrowing": it would open the whole album.
    if 'study_uid' in context and not (isinstance(context['study_uid'], str) and context['study_uid']):
        raise jwt.InvalidTokenError('The study_uid of the context claim is not a StudyInstanceUID')
    if 'study_uids' in context:
        study_uids = context['study_uids']
        if not (isinstance(study_uids, list) and study_uids and all(isinstance(uid, str) and uid for uid in study_uids)):
            raise jwt.InvalidTokenError('The study_uids of the context claim is not a list of StudyInstanceUIDs')
        if 'study_uid' in context:
            raise jwt.InvalidTokenError('The context claim has both study_uid and study_uids')
    if not isinstance(claims['scope'], str):
        raise jwt.InvalidTokenError('The scope claim is not a string')
    return claims


def study_uids_of(claims: dict) -> tuple[str, ...]:
    """The studies the token of ``claims`` (decoded) is held to: empty for the whole album."""
    context = claims['context']
    if 'study_uid' in context:
        return (context['study_uid'],)
    return tuple(context.get('study_uids', ()))


def scopes_of(claims: dict) -> frozenset[str]:
    return frozenset(claims['scope'].split())
