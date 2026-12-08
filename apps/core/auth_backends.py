"""Authentication backends."""

from django.contrib.auth.backends import ModelBackend


class SocialOnlyBackend(ModelBackend):
    """``ModelBackend`` that never authenticates a username/password pair.

    Used when a deployment turns local login off (``SOCIALACCOUNT_ONLY = True``), so every sign-in goes through its SSO provider.
    That setting only hides allauth's own password forms: the Django admin login form, and allauth's ``AuthenticationBackend``,
    would still accept a local password, e.g. a superuser made with ``createsuperuser``.
    Sessions, permissions and the social login, which logs users in without ``authenticate()``, keep working through ``ModelBackend``.
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        return None

    async def aauthenticate(self, request, username=None, password=None, **kwargs):
        """``ModelBackend.aauthenticate`` checks the password on its own, without ``authenticate()``: refused here too."""
        return None
