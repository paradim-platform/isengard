from django import forms
from django.utils.html import format_html, format_html_join


def form_errors_html(form: forms.BaseForm) -> str:
    """Every validation error of ``form``, prefixed with the label of the field it belongs to: what the token creation pages
    swap in under their form (HTMX) when it is refused."""
    messages = format_html_join(
        '',
        '<p class="text-red-400 text-sm">{}{}</p>',
        ((f'{form.fields[field].label}: ' if field in form.fields else '', error) for field, errors in form.errors.items() for error in errors),
    )
    return format_html('<div class="bg-red-500/20 border border-red-500 rounded-lg p-3 mt-2">{}</div>', messages)
