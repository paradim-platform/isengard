import json

from django import forms
from django.db import IntegrityError, transaction
from django.utils.translation import gettext_lazy as _, ngettext

from apps.albums.forms.fields import StewardChoiceField, album_steward_queryset, steward_queryset
from apps.albums.models import Album, Keyword

# Keywords of one album at most: a few words that sort albums, not an abstract.
MAX_KEYWORDS = 20


class KeywordsInput(forms.TextInput):
    """The text input of the keywords, with the keywords to suggest (``suggestions``, a queryset) read when it is rendered:
    the forms are built in async views, which must not query the database."""

    suggestions = None

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        names = [keyword.name for keyword in self.suggestions] if self.suggestions is not None else []
        context['widget']['attrs'].update({'data-keyword-picker': '', 'data-suggestions': json.dumps(names)})
        return context


class KeywordsField(forms.CharField):
    """The keywords of an album, typed as one text, separated by commas (FEAT-06); keyword_picker.js turns it into chips with
    the keywords of the project as suggestions. Cleaned into a list of names, without duplicates whatever the case."""

    def __init__(self, **kwargs):
        super().__init__(required=False, label=_('Keywords'), help_text=_('Separated by commas, e.g. MRI, brain, glioma.'), widget=KeywordsInput, **kwargs)

    def to_python(self, value) -> list[str]:
        names, seen = [], set()
        for name in (Keyword.normalize(part) for part in (value or '').split(',')):
            if name and name.casefold() not in seen:
                seen.add(name.casefold())
                names.append(name)
        return names

    def validate(self, value: list[str]) -> None:
        if len(value) > MAX_KEYWORDS:
            raise forms.ValidationError(ngettext('%(count)d keyword at most.', '%(count)d keywords at most.', MAX_KEYWORDS) % {'count': MAX_KEYWORDS}, code='max_keywords')
        if too_long := [name for name in value if len(name) > Keyword.MAX_LENGTH]:
            raise forms.ValidationError(_('A keyword has %(max)d characters at most: %(name)s') % {'max': Keyword.MAX_LENGTH, 'name': too_long[0]}, code='max_length')


def keywords_named(names: list[str]) -> list[Keyword]:
    """The keywords of ``names``, the existing ones reused whatever the case of their name, the others created."""
    keywords = []
    for name in names:
        keyword = Keyword.objects.filter(name__iexact=name).first()
        if keyword is None:
            try:
                with transaction.atomic():
                    keyword = Keyword.objects.create(name=name)
            except IntegrityError:
                # Created meanwhile by another request, under another case.
                keyword = Keyword.objects.get(name__iexact=name)
        keywords.append(keyword)
    return keywords


class AlbumForm(forms.ModelForm):
    stewards = StewardChoiceField(queryset=steward_queryset(), required=False, label=_('Stewards'))
    keywords = KeywordsField()
    field_order = ['name', 'description', 'keywords', 'category', 'curation_state', 'license', 'reference', 'contact_email', 'stewards']

    def __init__(self, *args, project=None, parent=None, **kwargs):
        """``parent``: the parent of a sub-album being created (an existing album's parent is read from it)."""
        super().__init__(*args, **kwargs)
        project = project or (self.instance.project if self.instance.project_id else None)
        self.project = project
        # The album whose sub-albums are the siblings of this one (None for a root album): its name is unique among them.
        self.parent_id = parent.pk if parent is not None else self.instance.parent_id
        if self.instance.pk:
            # Callables, read when the form is rendered: the database is not queried here, in an async view.
            instance = self.instance
            self.initial.setdefault('keywords', lambda: ', '.join(keyword.name for keyword in instance.keywords.all()))
        # The keywords of the project's albums, suggested.
        if project is not None:
            self.fields['keywords'].widget.suggestions = Keyword.objects.filter(albums__project=project).distinct()
        self.fields['description'].widget = forms.Textarea(attrs={'rows': 4})
        self.fields['description'].help_text = _('Up to 2,000 characters. Markdown: **bold**, *italics*, [link](https://…), lists.')
        if project is not None and 'stewards' in self.fields:
            self.fields['stewards'].queryset = album_steward_queryset(project, self.instance, parent_id=parent.pk if parent else None)
        if 'category' in self.fields:
            category = self.fields['category']
            if self.instance.is_frozen or self.instance.is_folder:
                # A frozen album keeps the Snapshot category, a folder the Folder one: shown, never changed.
                category.choices = [(self.instance.category, self.instance.get_category_display())]
                category.disabled = True
            else:
                # Snapshot is given by the freeze workflow only (apps.albums.services.freeze). Folder is chosen at creation:
                # an existing album, which may hold series, never becomes a folder.
                allowed = Album.Category.with_series() if self.instance.pk else Album.Category.selectable()
                category.choices = [(value, label) for value, label in category.choices if value in allowed or not value]
        if 'curation_state' in self.fields:
            # One level, or none: the empty choice says so in words rather than with dashes.
            curation_state = self.fields['curation_state']
            curation_state.choices = [('', _('Not specified')), *Album.CurationState.choices]
        for field in self.fields.values():
            field.widget.attrs['class'] = (
                'block w-full rounded-lg border border-white/10 bg-slate-900/50 px-4 py-2.5 '
                'text-white placeholder:text-slate-500 '
                'focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 '
                'transition-all'
            )

    def clean_name(self):
        # The name constraints (unique among the root albums of the project, or among the sub-albums of one album) are not
        # checked by ModelForm validation, since `project` and `parent` are not form fields.
        name = self.cleaned_data['name']
        if self.project is None:
            return name
        siblings = Album.objects.siblings(self.project.pk, self.parent_id).filter(name=name).exclude(pk=self.instance.pk)
        if siblings.exists():
            if self.parent_id is None:
                raise forms.ValidationError(_('An album with this name already exists in this project.'), code='unique')
            raise forms.ValidationError(_('A sub-album with this name already exists in this album.'), code='unique')
        return name

    def _save_m2m(self):
        super()._save_m2m()
        if 'keywords' in self.cleaned_data:
            self.instance.keywords.set(keywords_named(self.cleaned_data['keywords']))

    class Meta:
        model = Album
        fields = [
            'name',
            'description',
            'category',
            'curation_state',
            'stewards',
            'license',
            'reference',
            'contact_email',
        ]
        labels = {
            'name': _('Name'),
            'description': _('Description'),
            'category': _('Category'),
            'curation_state': _('Curation level'),
            'license': _('Licence or data use agreement'),
            'reference': _('DOI or reference'),
            'contact_email': _('Contact'),
        }


class AlbumDetailsForm(AlbumForm):
    """The details of the album's settings page: the stewards are set in its access table (``AlbumAccessForm``)."""

    stewards = None

    class Meta(AlbumForm.Meta):
        fields = ['name', 'description', 'category', 'curation_state', 'license', 'reference', 'contact_email']
