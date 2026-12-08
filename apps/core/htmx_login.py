"""LoginRequiredMiddleware that sends HTMX requests of an expired session to the sign-in page as a whole page.

Django's middleware answers a redirect. An HTMX request (live filters, infinite scroll, search as you type) follows it
without the browser noticing and swaps the sign-in page into the list it was refreshing: the list goes blank, or shows a
sign-in form inside the table. An HTMX request gets ``HX-Redirect`` instead, and htmx loads the sign-in page in place of
the current page, whose URL becomes the ``next`` of the sign-in.
"""

from urllib.parse import urlsplit

from django.contrib.auth.middleware import LoginRequiredMiddleware
from django.contrib.auth.views import redirect_to_login
from django.http import HttpRequest, HttpResponse
from django.shortcuts import resolve_url
from django.utils.http import url_has_allowed_host_and_scheme


class HtmxLoginRequiredMiddleware(LoginRequiredMiddleware):
    def process_view(self, request: HttpRequest, view_func, view_args, view_kwargs):
        # A public view first: Django asks request.user.is_authenticated first, which loads the session and the user from the
        # database for a view that lets everyone in anyway (a signed thumbnail URL is then served without any query).
        if not getattr(view_func, 'login_required', True):
            return None
        return super().process_view(request, view_func, view_args, view_kwargs)

    def handle_no_permission(self, request: HttpRequest, view_func) -> HttpResponse:
        if request.headers.get('HX-Request') != 'true':
            return super().handle_no_permission(request, view_func)

        # The page the user is on, not the fragment htmx asked for (e.g. ?page=3 of a list): only a URL of this site.
        current_url = request.headers.get('HX-Current-URL', '')
        if url_has_allowed_host_and_scheme(current_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            parts = urlsplit(current_url)
            next_path = f'{parts.path}?{parts.query}' if parts.query else parts.path or '/'
        else:
            next_path = request.get_full_path()

        login_url = redirect_to_login(next_path, resolve_url(self.get_login_url(view_func)), self.get_redirect_field_name(view_func))['Location']
        # 204: nothing to swap; htmx reads HX-Redirect first and navigates.
        return HttpResponse(status=204, headers={'HX-Redirect': login_url})
