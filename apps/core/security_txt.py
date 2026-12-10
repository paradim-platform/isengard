"""``/.well-known/security.txt`` (RFC 9116): where to report a vulnerability found on this deployment.

The contacts come from settings.SECURITY_CONTACTS (the SECURITY_CONTACT environment variable): each deployment names its own,
the people who run it, not the authors of Isengard. A contact is a URI (mailto:, https://, tel:); an address written without
its scheme is taken as a mailto:. Without a contact the file isn't served (404): an empty file helps nobody.

``Expires`` is required by the RFC, so that a file nobody maintains stops being trusted. Here the file is written at each request
from the configuration the deployment runs with: it is given EXPIRES_IN to live, the time a copy kept elsewhere stays good.
"""

from datetime import timedelta

from django.conf import settings
from django.http import Http404, HttpRequest, HttpResponse
from django.utils import timezone
from django.views.decorators.http import require_safe

EXPIRES_IN = timedelta(days=30)


def _uri(contact: str) -> str:
    """The contact as RFC 9116 wants it, a URI: an address written without a scheme is a mailto:."""
    return contact if ':' in contact else f'mailto:{contact}'


@require_safe
def security_txt(request: HttpRequest) -> HttpResponse:
    """GET /.well-known/security.txt. Public: it is read by security researchers and scanners, without an account."""
    contacts = settings.SECURITY_CONTACTS
    if not contacts:
        raise Http404
    expires = (timezone.now() + EXPIRES_IN).replace(microsecond=0)
    lines = [f'Contact: {_uri(contact)}' for contact in contacts]
    lines.append(f'Expires: {expires:%Y-%m-%dT%H:%M:%SZ}')
    return HttpResponse('\n'.join(lines) + '\n', content_type='text/plain; charset=utf-8')
