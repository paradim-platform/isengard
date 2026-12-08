"""allauth's login page, which also answers HEAD when local passwords are off, and starts the SSO by itself when it is the only way in.

With ``SOCIALACCOUNT_ONLY``, allauth's ``LoginView`` refuses every method but GET (PermissionDenied, logged with its traceback),
HEAD included: link previews (Teams, Slack) and uptime probes that follow the redirect of ``HEAD /`` get a 403. HEAD runs the
GET of the page instead; the server sends its headers without the body. POST, the password form, stays refused.

With local passwords off and a single SSO provider, the page has one button, which leads to a second page with one more
button (allauth's POST confirmation, ``SOCIALACCOUNT_LOGIN_ON_GET = False``). The page submits that confirmation itself
(``sso_autostart_url``, see ``allauth/layouts/base.html``): same POST, same CSRF token, one redirect to the provider. It waits
for a click when it has a message to show (signed out: the provider's session would sign the user straight back in; an
error), and when it has started the SSO less than ``SSO_AUTOSTART_GUARD`` ago, so that a session lost after the provider's
callback cannot loop between the two.
"""

from typing import Any

from allauth.account import views as allauth_views
from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter, get_adapter as get_social_adapter
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import REDIRECT_FIELD_NAME
from django.contrib.auth.decorators import login_not_required
from django.http import HttpRequest
from django.http.response import HttpResponseBase
from django.utils.decorators import method_decorator

SSO_AUTOSTART_COOKIE = 'isengard_sso_autostart'
SSO_AUTOSTART_GUARD = 120  # seconds


def single_sso_provider(request: HttpRequest):
    """The SSO provider of the deployment when it has exactly one, else None."""
    providers = get_social_adapter().list_providers(request)
    return providers[0] if len(providers) == 1 else None


class AccountAdapter(DefaultAccountAdapter):
    """allauth's adapter, without the "Successfully signed in" message.

    The pages of the application don't show messages: it waited in the browser until the login page, the next time the user
    saw it (session expired, signed out), and told them they were signed in above a sign-in button.
    """

    def add_message(self, request: HttpRequest, level: int, message_template: str | None = None, *args: Any, **kwargs: Any) -> None:
        if message_template == 'account/messages/logged_in.txt':
            return
        super().add_message(request, level, message_template, *args, **kwargs)

    def is_open_for_signup(self, request: HttpRequest) -> bool:
        """The local sign-up form, closed by ``ACCOUNT_LOCAL_SIGNUP = False`` (prod.py: accounts made by an administrator)."""
        return getattr(settings, 'ACCOUNT_LOCAL_SIGNUP', True)


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    """allauth's adapter, whose first SSO sign-in still creates the account when the local sign-up form is closed.

    allauth's default asks the account adapter, which ``ACCOUNT_LOCAL_SIGNUP`` closes for local passwords only.
    """

    def is_open_for_signup(self, request: HttpRequest, sociallogin: Any) -> bool:
        return True


# as_view() copies the attributes of dispatch(): LoginRequiredMiddleware reads login_not_required from it.
@method_decorator(login_not_required, name='dispatch')
class LoginView(allauth_views.LoginView):
    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if request.method != 'HEAD':
            return super().dispatch(request, *args, **kwargs)
        request.method = 'GET'
        try:
            return super().dispatch(request, *args, **kwargs)
        finally:
            request.method = 'HEAD'

    def get_context_data(self, **kwargs: Any) -> dict:
        context = super().get_context_data(**kwargs)
        context['sso_autostart_url'] = self._sso_autostart_url()
        return context

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        response = super().get(request, *args, **kwargs)
        if getattr(response, 'context_data', None) and response.context_data.get('sso_autostart_url'):
            response.set_cookie(SSO_AUTOSTART_COOKIE, '1', max_age=SSO_AUTOSTART_GUARD, httponly=True, samesite='Lax', secure=request.is_secure())
        return response

    def _sso_autostart_url(self) -> str | None:
        """The provider's login URL, when the page should start the SSO by itself; else None."""
        request = self.request
        if not getattr(settings, 'SOCIALACCOUNT_ONLY', False) or request.COOKIES.get(SSO_AUTOSTART_COOKIE):
            return None
        if len(messages.get_messages(request)):
            return None
        provider = single_sso_provider(request)
        if provider is None:
            return None
        params = {'process': 'login'}
        if next_url := request.GET.get(REDIRECT_FIELD_NAME):
            params['next'] = next_url
        return provider.get_login_url(request, **params)
