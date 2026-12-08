"""The buttons every row of a list repeats: copy a value, star an album.

Tags rather than ``{% include %}``: a page of 50 studies renders some 300 of them, and an include pushes a context and renders
a template each time. They hold no CSRF token: the star posts through the page's single form (``#post-form``, base.html),
so that the HTMX fragments of the rows carry no secret.
"""

from django import template
from django.urls import reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe
from django.utils.translation import gettext

from apps.core.templatetags.icons import icon_svg

register = template.Library()


@register.simple_tag
def copy_button(value: str) -> str:
    """Copies ``value`` in one click, next to where it is shown. The click handler is in base.html: it stops the click, so the
    row around (a study to expand, an album to open) does not react. Styled by ``.copy-button`` (styles.css)."""
    label = gettext('Copy to clipboard')
    return format_html(
        '<button type="button" data-copy-text="{}" title="{}" aria-label="{}" class="copy-button">{}</button>',
        value,
        label,
        label,
        icon_svg('copy', 'h-3.5 w-3.5', data='data-copy-icon'),
    )


@register.simple_tag
def favorite_button(album, is_favorite: bool, compact: bool = False) -> str:
    """The star of an album (its page, or its row with ``compact``), swapped by HTMX with its new state. The album row around
    ignores a click on a button (albums.html): the star does not open the album.

    Without JS, the button submits the page's ``#post-form`` (and its CSRF token) to ``favorite_album`` with its own
    ``favorite`` value, which brings the user back to the album page. With HTMX, the token goes in the X-CSRFToken header
    that ``<body>`` gives every request.
    """
    url = reverse('favorite_album', args=[album.album_id])
    label = gettext('Remove from favorites') if is_favorite else gettext('Add to favorites')
    color = 'text-amber-400' if is_favorite else 'text-slate-500 hover:text-amber-300'
    return format_html(
        '<button type="submit" form="post-form" formaction="{url}" name="favorite" value="{value}" hx-post="{url}"{vals} hx-target="this" hx-swap="outerHTML"'
        ' aria-pressed="{pressed}" title="{label}" aria-label="{label}"'
        ' class="favorite-toggle {padding} {color}">{icon}</button>',
        url=url,
        value='0' if is_favorite else '1',
        vals=mark_safe(' hx-vals=\'{"compact": "1"}\'') if compact else '',  # noqa: S308 (a constant)
        pressed='true' if is_favorite else 'false',
        label=label,
        padding='p-0.5' if compact else 'p-1',
        color=color,
        icon=icon_svg('star', 'h-4 w-4' if compact else 'h-5 w-5', fill='currentColor' if is_favorite else 'none'),
    )
