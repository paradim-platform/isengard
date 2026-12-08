"""``{{ text|markdown }}``: the restricted Markdown of the texts superusers write in the admin (the announcements, FEAT-04).

Paragraphs, line breaks, **bold**, *italics*, `code`, [links](https://…) and lists: nothing else, and never raw HTML
(markdown-it-py with ``html`` off, so ``<script>`` is shown as text). A link must be http, https or mailto, and opens in
a new tab without giving it access to the page.
"""

import html

from django import template
from django.utils.html import strip_tags
from django.utils.safestring import mark_safe
from markdown_it import MarkdownIt

register = template.Library()

SCHEMES = ('http:', 'https:', 'mailto:')


def _validate_link(url: str) -> bool:
    return url.strip().lower().startswith(SCHEMES)


def _render_link_open(renderer, tokens, index, options, env):
    tokens[index].attrSet('rel', 'noopener noreferrer')
    tokens[index].attrSet('target', '_blank')
    return renderer.renderToken(tokens, index, options, env)


_markdown = MarkdownIt('zero', {'html': False, 'linkify': False, 'breaks': True}).enable(['emphasis', 'backticks', 'link', 'list', 'newline'])
_markdown.validateLink = _validate_link
_markdown.add_render_rule('link_open', _render_link_open)


def render(text: str) -> str:
    """The HTML of ``text``: markdown-it escapes everything it does not turn into one of the elements above."""
    return _markdown.render(text or '')


@register.filter
def markdown_text(text: str) -> str:
    """``text`` without its Markdown: what it reads as, on one line (an album row, a tooltip)."""
    # Unescaped: the template escapes it again where it is shown.
    return html.unescape(' '.join(strip_tags(render(text)).split()))


@register.filter(name='markdown')
def markdown_filter(text: str) -> str:
    return mark_safe(render(text))  # noqa: S308 (markdown-it with html off escapes the text)


@register.filter
def announcement_title(announcement, language: str) -> str:
    """The title of an announcement in ``language``, else in English."""
    return announcement.title(language)


@register.filter
def announcement_body(announcement, language: str) -> str:
    """The text of an announcement in ``language``, else in English."""
    return announcement.body(language)
