"""``{% dedent %}``: the rows of a list without the indentation of their template.

A page of 50 studies sends some 50 KB of leading spaces. ``{% spaceless %}`` would also remove the space between a value and
its copy button (``</span> <button``), which the layout relies on: only the whitespace starting a line goes, the line breaks
stay, so the text and its inline spacing render the same. Not for ``<pre>`` or ``<textarea>`` content.
"""

import re

from django import template
from django.utils.safestring import mark_safe

register = template.Library()

_INDENT = re.compile(r'\n\s+')


class DedentNode(template.Node):
    def __init__(self, nodelist: template.NodeList):
        self.nodelist = nodelist

    def render(self, context) -> str:
        # The content is rendered (and escaped) by its nodes: removing whitespace keeps it safe.
        return mark_safe(_INDENT.sub('\n', self.nodelist.render(context).strip()))  # noqa: S308


@register.tag
def dedent(parser, token) -> DedentNode:
    nodelist = parser.parse(('enddedent',))
    parser.delete_first_token()
    return DedentNode(nodelist)
