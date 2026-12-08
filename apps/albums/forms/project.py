from django import forms
from django.utils.translation import gettext_lazy as _

from apps.albums.forms.fields import StewardChoiceField, steward_queryset
from apps.albums.models import Project

TEXT_INPUT_CLASS = (
    'block w-full rounded-lg border border-white/10 bg-slate-900/50 px-4 py-2.5 '
    'text-white placeholder:text-slate-500 '
    'focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 '
    'transition-all'
)

CHECKBOX_CLASS = 'h-4 w-4 rounded border-white/10 bg-slate-900/50 text-sky-500 focus:ring-1 focus:ring-sky-500'

SELECT_MULTIPLE_CLASS = (
    'block w-full rounded-lg border border-white/10 bg-slate-900/50 px-4 py-2.5 '
    'text-white focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 '
    'transition-all min-h-16'
)


class ProjectForm(forms.ModelForm):
    stewards = StewardChoiceField(queryset=steward_queryset(), label=_('Stewards'))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs['class'] = CHECKBOX_CLASS
            elif isinstance(field.widget, forms.SelectMultiple):
                field.widget.attrs['class'] = SELECT_MULTIPLE_CLASS
            else:
                field.widget.attrs['class'] = TEXT_INPUT_CLASS

    class Meta:
        model = Project
        fields = [
            'name',
            'description',
            'public',
            'stewards',
            'ethics_number',
        ]
        labels = {
            'name': _('Name'),
            'description': _('Description'),
            'public': _('Public'),
            'ethics_number': _('Ethics number'),
        }
        widgets = {
            'description': forms.Textarea(attrs={'rows': 5}),
        }


class ProjectDetailsForm(ProjectForm):
    """The details of the project's settings page: the stewards are set in its access table (``ProjectAccessForm``)."""

    stewards = None

    class Meta(ProjectForm.Meta):
        fields = ['name', 'description', 'public', 'ethics_number']
