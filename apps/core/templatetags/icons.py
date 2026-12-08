"""The icons of the pages: ``{% icon "copy" "h-4 w-4" %}`` draws a symbol of the sprite that base.html holds once.

A list repeats the same few icons on every row: drawn inline, their paths made up nearly half of an album page (627 ``<svg>``
for 50 studies). A ``<use>`` of a ``<symbol>`` of the sprite (theme/templates/partials/icons.html) weighs a tenth, and an HTMX
fragment uses the symbols of the page it is swapped into. The stroke of each icon is set on its symbol; ``fill`` is the only
attribute an icon varies by use (the star of a favorite album is filled), hence the only option.
"""

from django import template
from django.utils.html import format_html

register = template.Library()

# The symbols of theme/templates/partials/icons.html, without their ``icon-`` prefix (a test checks they match).
ICONS = frozenset(
    {
        *('check', 'chevron-down', 'copy', 'duplicate', 'export', 'eye', 'lock', 'moon', 'pencil', 'sort', 'sort-asc', 'sort-desc', 'star', 'sun', 'tag', 'trash'),
        # The album categories (apps.albums.templatetags.categories).
        *('camera', 'cpu-chip', 'folder', 'photo', 'user'),
    }
)


def icon_svg(name: str, css_class: str = '', *, fill: str = '', data: str = '') -> str:
    """The ``<svg>`` drawing the symbol ``icon-<name>``. ``fill`` only for the star, the other symbols setting theirs;
    ``data``: a valueless ``data-*`` attribute, for a script to find the icon."""
    if name not in ICONS:
        raise ValueError(f'Unknown icon: {name!r}')
    attributes = format_html(' fill="{}"', fill) if fill else ''
    if data:
        attributes = format_html('{} {}', attributes, data)
    return format_html('<svg class="{}"{} aria-hidden="true"><use href="#icon-{}"></use></svg>', css_class, attributes, name)


@register.simple_tag
def icon(name: str, css_class: str = '', fill: str = '') -> str:
    """``{% icon "trash" "h-5 w-5" %}``; ``fill="currentColor"`` fills an icon drawn by its stroke (the star)."""
    return icon_svg(name, css_class, fill=fill)
