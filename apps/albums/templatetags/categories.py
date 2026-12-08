"""The icon of an album's category, before its name: in the album tree of the project page (a row each) and on the album page."""

from django import template
from django.utils.html import format_html

from apps.albums.models import Album
from apps.core.templatetags.icons import icon_svg

register = template.Library()

# A symbol of the sprite (apps.core.templatetags.icons) for each category; a test checks that none is missing.
CATEGORY_ICONS = {
    Album.Category.ACQUISITION: 'photo',  # the images as they were acquired
    Album.Category.HUMAN: 'user',  # the work of a person
    Album.Category.ALGO: 'cpu-chip',  # the output of an algorithm
    Album.Category.FOLDER: 'folder',  # sub-albums, no series of its own
    Album.Category.SNAPSHOT: 'camera',  # a frozen album: a picture of another one, taken once
}


@register.simple_tag
def category_icon(album: Album, css_class: str = '') -> str:
    """``{% category_icon album "h-4 w-4 text-sky-300" %}``: the icon of the album's category, with the category as its
    tooltip; nothing for an album without a category. A tag, as the rows of the project page repeat it."""
    icon = CATEGORY_ICONS.get(album.category)
    if icon is None:
        return ''
    return format_html('<span title="{}">{}</span>', album.get_category_display(), icon_svg(icon, css_class))
