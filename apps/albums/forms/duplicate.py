from django import forms
from django.utils.translation import gettext_lazy as _

from apps.albums.models import Album
from apps.albums.services.album_duplication import NAME_MAX_LENGTH, Mode, default_copy_name

INPUT_CLASSES = (
    'block w-full rounded-lg border border-white/10 bg-slate-900/50 px-4 py-2.5 text-white placeholder:text-slate-500 '
    'focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 transition-all'
)

PARENT_NAME_PREFIX = 'parent_name_'

MODE_LABELS = {
    Mode.LINEAGE: _('With its parent albums'),
    Mode.MERGED: _('Everything in one album'),
    Mode.ALBUM: _('Only the data of this sub-album'),
}


class DuplicateAlbumForm(forms.Form):
    """Duplicating ``source`` (``services.album_duplication``): how (``mode``, for a sub-album only), the name and category of
    its copy and, with its parent albums, the names of their copies.

    The name of the copy that is a root album (the album's, or its root album's in ``LINEAGE``) is checked against ``taken``,
    the names of the project's root albums, read by the view: the other copies are sub-albums of new albums. The form queries nothing,
    the service checks them again when it creates the copies. The fields of the parents' names (``parent_fields``) are
    required in ``LINEAGE`` mode only; the page shows them only then.
    """

    mode = forms.ChoiceField(choices=[(mode.value, label) for mode, label in MODE_LABELS.items()], widget=forms.RadioSelect, label=_('What to copy'))
    name = forms.CharField(max_length=NAME_MAX_LENGTH, label=_('Name of the copy'))
    # Snapshot is the category of the frozen albums only: a copy is never frozen. Nor is it a folder, since it holds series.
    category = forms.ChoiceField(choices=[('', '---------'), *((v, label) for v, label in Album.Category.choices if v in Album.Category.with_series())], label=_('Category'))

    def __init__(self, *args, source: Album, parents: list[Album], taken: set[str], **kwargs):
        super().__init__(*args, **kwargs)
        self.source = source
        self.parents = parents
        self.taken = taken
        if source.parent_id is None:
            # A root album has no parent to copy: the copy holds its series.
            del self.fields['mode']
        else:
            self.fields['mode'].initial = Mode.LINEAGE.value
        self.fields['name'].initial = default_copy_name(source.name, taken)
        if source.category in Album.Category.with_series():
            self.fields['category'].initial = source.category
        else:
            self.fields['category'].help_text = _('The copy of a frozen album is a live album: choose its category.')
        used = taken | {self.fields['name'].initial}
        for parent in parents:
            field = forms.CharField(max_length=NAME_MAX_LENGTH, required=False, label=parent.name, initial=default_copy_name(parent.name, used))
            used.add(field.initial)
            field.parent = parent
            self.fields[f'{PARENT_NAME_PREFIX}{parent.album_id}'] = field
        for name, field in self.fields.items():
            if name != 'mode':
                field.widget.attrs['class'] = INPUT_CLASSES

    @property
    def main_fields(self) -> list[forms.BoundField]:
        """The name and the category of the copy of the album."""
        return [self['name'], self['category']]

    @property
    def parent_fields(self) -> list[forms.BoundField]:
        """The fields of the names of the parents' copies, root first."""
        return [self[f'{PARENT_NAME_PREFIX}{parent.album_id}'] for parent in self.parents]

    @property
    def selected_mode(self) -> str:
        """The mode the page shows as chosen: the one sent, else the initial one."""
        if 'mode' not in self.fields:
            return Mode.ALBUM.value
        return self['mode'].value() or Mode.LINEAGE.value

    def clean_mode(self) -> Mode:
        return Mode(self.cleaned_data['mode'])

    def clean_name(self) -> str:
        name = self.cleaned_data['name']
        if self.cleaned_data.get('mode', Mode.ALBUM) == Mode.LINEAGE:
            # A sub-album of the copy of its parent: a new album, which has no other sub-album.
            return name
        return self._free_name(name)

    def clean(self):
        cleaned_data = super().clean()
        cleaned_data.setdefault('mode', Mode.ALBUM)
        cleaned_data['parent_names'] = {}
        if cleaned_data['mode'] != Mode.LINEAGE:
            return cleaned_data
        names = {cleaned_data.get('name')}
        for parent in self.parents:
            field_name = f'{PARENT_NAME_PREFIX}{parent.album_id}'
            value = (cleaned_data.get(field_name) or '').strip()
            if field_name in self.errors:
                continue
            if not value:
                self.add_error(field_name, forms.ValidationError(self.fields[field_name].error_messages['required'], code='required'))
                continue
            try:
                # Only the copy of the root album is a root album, whose name the other root albums may already hold.
                value = self._free_name(value) if parent is self.parents[0] else value
            except forms.ValidationError as error:
                self.add_error(field_name, error)
                continue
            if value in names:
                self.add_error(field_name, forms.ValidationError(_('Two copies cannot have the same name.'), code='duplicate'))
                continue
            names.add(value)
            cleaned_data['parent_names'][parent.album_id] = value
        return cleaned_data

    def _free_name(self, name: str) -> str:
        if name in self.taken:
            raise forms.ValidationError(_('An album with this name already exists in this project.'), code='unique')
        return name
