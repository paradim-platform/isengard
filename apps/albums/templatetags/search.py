import re

from django import template
from django.utils.html import escape
from django.utils.safestring import SafeString, mark_safe

from apps.albums.services.study_search import search_terms

register = template.Library()


@register.filter
def highlight(value, query: str) -> SafeString:
    """``value``, HTML-escaped, with every word of the search ``query`` in a ``<mark>`` (case-insensitive)."""
    text = '' if value is None else str(value)
    terms = sorted(set(search_terms(query or '')), key=len, reverse=True)
    if not text or not terms:
        return escape(text)
    # The longest terms first: "jo" must not cut "john" short. Escaping each piece keeps the markup safe.
    pattern = re.compile('|'.join(re.escape(term) for term in terms), re.IGNORECASE)
    pieces, position = [], 0
    for match in pattern.finditer(text):
        pieces.append(escape(text[position : match.start()]))
        pieces.append(f'<mark class="rounded bg-sky-400/25 px-0.5 text-inherit">{escape(match.group())}</mark>')
        position = match.end()
    pieces.append(escape(text[position:]))
    return mark_safe(''.join(pieces))  # noqa: S308 (every piece of the text is escaped above)
