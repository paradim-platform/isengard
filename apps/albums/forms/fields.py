from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Q


def steward_queryset():
    """Users offered as stewards, ordered for display."""
    return get_user_model().objects.order_by('first_name', 'last_name', 'username')


def album_steward_queryset(project, album=None, parent_id=None):
    """Users who can be made stewards of an album of ``project``, ordered for display.

    Album stewards administer the album, so they are chosen among the project's stewards and members
    (directly or through a group). For a sub-album (of ``parent_id``, or of ``album``'s parent), among the
    users who see its parent: its stewards, its members (directly or through a group) and the project's
    stewards, as for the sub-album's members (sub-album member ⊆ parent member). A steward who does not see
    the parent would not even find the sub-album in the album tree. The album's current stewards stay
    selectable so that albums created before this rule can still be edited.
    """
    if parent_id is None and album is not None:
        parent_id = album.parent_id
    if parent_id is None:
        candidates = Q(stewarded_projects=project) | Q(projectmembership__project=project) | Q(groups__projectmembership__project=project)
    else:
        candidates = Q(stewarded_projects=project) | Q(stewarded_albums=parent_id) | Q(albummembership__album=parent_id) | Q(groups__albummembership__album=parent_id)
    if album is not None and album.pk:
        candidates |= Q(stewarded_albums=album)
    return steward_queryset().filter(candidates).distinct()


def user_label(user) -> str:
    """How a user is shown in the user pickers: 'Full Name - email', so that both can be searched."""
    full_name = user.get_full_name()
    if full_name and user.email:
        return f'{full_name} - {user.email}'
    return full_name or user.email or user.username


class UserPickerMixin:
    """Labels each user with ``user_label`` and marks the select for the searchable picker (``partials/tomselect_users.html``).

    Used by the stewards fields of the creation forms and by the members field of the settings pages (``forms/access.py``).
    """

    def label_from_instance(self, user):
        return user_label(user)

    def widget_attrs(self, widget):
        return {**super().widget_attrs(widget), 'data-user-picker': ''}


class StewardChoiceField(UserPickerMixin, forms.ModelMultipleChoiceField):
    """Multi-select steward field."""
