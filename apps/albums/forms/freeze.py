from django import forms
from django.contrib.auth import get_user_model
from django.utils.translation import gettext_lazy as _

from apps.albums.forms.access import MembersChoiceField
from apps.albums.forms.fields import steward_queryset
from apps.albums.models import Album, ProjectMembership

User = get_user_model()

INPUT_CLASSES = (
    'block w-full rounded-lg border border-white/10 bg-slate-900/50 px-4 py-2.5 text-white placeholder:text-slate-500 '
    'focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 transition-all'
)


class FreezeAlbumForm(forms.Form):
    """Freezing ``source``: the name of the frozen album, and the people who get access to it (with no permission).

    The frozen album is a root album of the project: like any album member, those people must be members of the project.
    """

    name = forms.CharField(max_length=Album._meta.get_field('name').max_length, label=_('Name'))
    members = MembersChoiceField(queryset=User.objects.none(), required=False, label=_('Members'))

    def __init__(self, *args, source: Album, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.source = source
        project_members = ProjectMembership.objects.filter(project_id=source.project_id, user__isnull=False).values('user')
        self.fields['members'].queryset = steward_queryset().filter(pk__in=project_members).exclude(pk=user.pk)
        self.fields['name'].widget.attrs['class'] = INPUT_CLASSES
        self.fields['members'].widget.attrs['class'] = INPUT_CLASSES

    def clean_name(self):
        name = self.cleaned_data['name']
        # The frozen album is a root album: its name is unique among the root albums of the project.
        if Album.objects.siblings(self.source.project_id, None).filter(name=name).exists():
            raise forms.ValidationError(_('An album with this name already exists in this project.'), code='unique')
        return name
