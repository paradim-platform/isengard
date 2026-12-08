from django import template

from apps.external_viewer import launch

register = template.Library()


@register.simple_tag
def external_viewer_enabled() -> bool:
    """{% external_viewer_enabled as show_external_viewer %}: whether the album page offers to open the external viewer."""
    return launch.enabled()
