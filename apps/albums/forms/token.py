from django import forms
from django.utils.translation import gettext_lazy as _

from apps.albums.models import Token
from apps.albums.models.token import expiration_date_error
from apps.albums.services.tokens import ReadAccess

# The scope of the reads of a token of a sub-album (Token.reads_parent_albums), as sent by the page's radio buttons.
ALBUM_ONLY, WITH_PARENT_ALBUMS = '0', '1'


class TokenForm(forms.ModelForm):
    """``access``: the read accesses the user may give (``services.tokens.read_access``); the others are offered disabled.

    ``reads_parent_albums`` (the scope of the reads) is a field of a sub-album whose parent albums the user sees only.
    """

    reads_parent_albums = forms.TypedChoiceField(
        choices=[(ALBUM_ONLY, _('This album only')), (WITH_PARENT_ALBUMS, _('This album and its parent albums'))],
        coerce=lambda value: value == WITH_PARENT_ALBUMS,
        empty_value=False,
        required=False,
        widget=forms.RadioSelect,
        label=_('Studies the token reads'),
    )

    def __init__(self, *args, access: ReadAccess, **kwargs):
        super().__init__(*args, **kwargs)
        self.access = access
        # The page opens with the widest read access the user may give; the model defaults stay False for the API.
        self.fields['can_read'].initial = access.read
        self.fields['can_read_metadata'].initial = access.metadata and not access.read
        if access.has_parents:
            # The widest scope the opening read access allows: the parent albums too when the user may give it, else this album.
            self.fields['reads_parent_albums'].initial = WITH_PARENT_ALBUMS if access.with_parents(access.read) else ALBUM_ONLY
        else:
            # A root album, or parents the user does not see: the token reads this album only, there is nothing to choose.
            del self.fields['reads_parent_albums']
        # Disabled on the page only: a read access sent all the same is refused with its reason by create_album_token.
        for field_name, allowed in (('can_read', access.read), ('can_read_metadata', access.metadata)):
            if not allowed:
                self.fields[field_name].widget.attrs['disabled'] = True
        for field_name, field in self.fields.items():
            if field_name == 'reads_parent_albums':
                continue
            if field_name == 'expiration_date':
                field.widget.attrs['class'] = 'block w-auto max-w-80 rounded-lg border border-white/10 bg-slate-900/50 px-4 py-2.5 text-white'
            else:
                field.widget.attrs['class'] = (
                    'block w-full rounded-lg border border-white/10 bg-slate-900/50 px-4 py-2.5 '
                    'text-white placeholder:text-slate-500 '
                    'focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 '
                    'transition-all'
                )

    def clean_expiration_date(self):
        expiration_date = self.cleaned_data['expiration_date']
        if error := expiration_date_error(expiration_date):
            raise forms.ValidationError(error)
        return expiration_date

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data is None:
            return None

        can_read = cleaned_data.get('can_read')
        can_read_metadata = cleaned_data.get('can_read_metadata')
        can_write = cleaned_data.get('can_write')

        if not can_read and not can_read_metadata and not can_write:
            self.add_error(None, _('You must select at least one permission.'))

        return cleaned_data

    class Meta:
        model = Token
        fields = [
            'description',
            'can_read',
            'can_read_metadata',
            'can_write',
            'expiration_date',
        ]
        labels = {
            'description': _('Description'),
            'can_read': _('Read access'),
            'can_read_metadata': _('Metadata read access'),
            'can_write': _('Write access'),
            'expiration_date': _('Expiration date'),
        }
        widgets = {
            # <input type="date"> only reads ISO dates, whatever the active language's date format.
            'expiration_date': forms.DateInput(
                format='%Y-%m-%d',
                attrs={
                    'type': 'date',
                },
            )
        }
