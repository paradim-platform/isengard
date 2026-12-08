from django import forms
from django.utils.translation import gettext_lazy as _

from apps.albums.models.token import default_expiration_date, expiration_date_error
from apps.albums.models.user_token import UserToken

_INPUT_CLASS = (
    'block w-full rounded-lg border border-white/10 bg-slate-900/50 px-4 py-2.5 text-white placeholder:text-slate-500 '
    'focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 transition-all'
)
_DATE_INPUT_CLASS = 'block w-auto max-w-80 rounded-lg border border-white/10 bg-slate-900/50 px-4 py-2.5 text-white'


class UserTokenForm(forms.ModelForm):
    """The creation form of a personal API token, laid out like the album token form (``TokenForm``)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A month from now, computed per form: the model's callable default would also render a hidden "initial" field.
        expiration = self.fields['expiration_date']
        expiration.initial = default_expiration_date
        expiration.show_hidden_initial = False
        for field_name, field in self.fields.items():
            field.widget.attrs['class'] = _DATE_INPUT_CLASS if field_name == 'expiration_date' else _INPUT_CLASS

    def clean_expiration_date(self):
        expiration_date = self.cleaned_data['expiration_date']
        if error := expiration_date_error(expiration_date):
            raise forms.ValidationError(error)
        return expiration_date

    class Meta:
        model = UserToken
        fields = ['name', 'description', 'expiration_date']
        labels = {
            'name': _('Name'),
            'description': _('Description'),
            'expiration_date': _('Expiration date'),
        }
        # The messages of the former inline form of the token page, already translated.
        error_messages = {
            'name': {'required': _('Token name is required.')},
            'expiration_date': {'required': _('An expiration date is required.'), 'invalid': _('Invalid expiration date format.')},
        }
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': _('e.g. My ingestion script'), 'autofocus': True}),
            'description': forms.TextInput(attrs={'placeholder': _('What is this token used for?')}),
            # <input type="date"> only reads ISO dates, whatever the active language's date format.
            'expiration_date': forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}),
        }
