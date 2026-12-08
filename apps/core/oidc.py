"""OpenID Connect provider: the claims Isengard gives to the applications that sign their users in through it.

django-oauth-toolkit serves the provider at /o/ (config/urls.py); applications are registered in the admin. ``sub`` is the
user's pk. ``azure_oid`` is the user's Azure object id (their Microsoft social account), which PARADIM applications that
signed users in with Azure before used as their username: they find their existing accounts with it.
"""

from allauth.socialaccount.models import SocialAccount
from oauth2_provider.oauth2_validators import OAuth2Validator as BaseOAuth2Validator

# The social provider whose account id is the ``azure_oid`` claim.
AZURE_PROVIDER = 'microsoft'


def azure_object_id(user) -> str | None:
    """The user's Azure object id, None for a user who never signed in with Microsoft (local accounts, development)."""
    return SocialAccount.objects.filter(user=user, provider=AZURE_PROVIDER).values_list('uid', flat=True).first()


class OAuth2Validator(BaseOAuth2Validator):
    # Claims are only given for the scopes they belong to: without this entry, ``azure_oid`` would never be given.
    oidc_claim_scope = BaseOAuth2Validator.oidc_claim_scope | {'azure_oid': 'profile'}

    def get_additional_claims(self, request) -> dict:
        user = request.user
        claims = {
            'name': user.get_full_name() or user.get_username(),
            'given_name': user.first_name,
            'family_name': user.last_name,
            'preferred_username': user.get_username(),
            'email': user.email,
        }
        if oid := azure_object_id(user):
            claims['azure_oid'] = oid
        return claims
