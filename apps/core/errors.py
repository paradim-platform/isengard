"""The 404 page of the web UI (``handler404`` in config/urls.py), with one of a few Isengard-themed texts drawn at random.

Django calls the handler synchronously, under ASGI too: it can't be an ``async def`` view.
"""

import random

from django.http import HttpRequest, HttpResponseNotFound
from django.template import loader
from django.utils.translation import gettext_lazy as _
from django.views.decorators.csrf import requires_csrf_token

LOST_MESSAGES = [
    {
        'title': _('404 - This tunnel does not exist'),
        'body': _('You have lost your way in the depths of Isengard. No machinery and no archive lie at these coordinates.'),
        'hint': _('Venture no deeper into the forges of the tower: turn back towards known lands.'),
        'action': _('Return to the command centre'),
    },
    {
        'title': _('404 - Beyond the sight of Orthanc'),
        'body': _('Even the full might of Isengard could not find this page. This cog seems to have been removed from the great machine.'),
        'hint': _('Check the link you followed, or ask the keepers of the tower for help.'),
        'action': _('Back to the surface'),
    },
    {
        'title': _('404 - Dead end'),
        'body': _('Your search has led you into a sealed shaft of Isengard. There is neither light nor data down here.'),
        'hint': _('Fly, you fools!... Or simply use the button below to find your way back.'),
        'action': _('Flee to the home page'),
    },
    {
        'title': _('404 - Trail lost'),
        'body': _('The scouts are adamant: what you are looking for is nowhere in the records of Isengard.'),
        'hint': _('The enemy must have covered the trail. Best to start again from the foot of the tower.'),
        'action': _('Return to the gates of Isengard'),
    },
]


# The CSRF token of the header's forms (language picker, log out), as in Django's own page_not_found.
@requires_csrf_token
def page_not_found(request: HttpRequest, exception: Exception) -> HttpResponseNotFound:
    template = loader.get_template('404.html')
    return HttpResponseNotFound(template.render({'lost': random.choice(LOST_MESSAGES)}, request))  # noqa: S311 (a text, not a secret)
