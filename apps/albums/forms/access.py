"""The access table of the settings pages of a project and of an album.

The people who have access are a chips field (``members``), the same picker as the stewards'. The table below it has a row per
person: a Steward checkbox and, for an album, a checkbox per permission. Each checkbox column is a multiple choice field named
after it, whose values are the ids of the checked rows (``stewards``, ``can_upload``…). A group membership created before groups
were set aside keeps its row: its id is kept in ``groups`` and its permissions in ``group_<permission>``.

The forms are saved with the details, by ``save()`` inside a transaction.
"""

from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Q, QuerySet
from django.utils.translation import gettext_lazy as _

from apps.albums.forms.fields import StewardChoiceField, album_steward_queryset, steward_queryset, user_label
from apps.albums.models import Album, AlbumMembership, Project, ProjectMembership
from apps.albums.services.access import LOCKED_DENIED
from apps.albums.services.members import join_parent_albums, member_candidates

User = get_user_model()


class MembersChoiceField(StewardChoiceField):
    """The people who have access: the stewards' picker."""


def _checked(queryset: QuerySet) -> forms.ModelMultipleChoiceField:
    """A checkbox column of the table: the ids of its checked rows."""
    return forms.ModelMultipleChoiceField(queryset=queryset, required=False)


class AccessForm(forms.Form):
    """Shared base: ``members``, ``stewards`` and the kept group memberships. Subclasses set the querysets and save."""

    members = MembersChoiceField(queryset=User.objects.none(), required=False, label=_('Members'))
    stewards = _checked(User.objects.none())
    groups = _checked(ProjectMembership.objects.none())

    permissions: tuple[str, ...] = ()

    def __init__(self, *args, users: QuerySet, group_memberships: QuerySet, can_set_stewards: bool, **kwargs):
        super().__init__(*args, **kwargs)
        self.can_set_stewards = can_set_stewards
        self.group_memberships = group_memberships
        self.fields['members'].queryset = users
        self.fields['stewards'].queryset = users
        self.fields['groups'].queryset = group_memberships
        for name in self.permissions:
            self.fields[name] = _checked(users)
            self.fields[f'group_{name}'] = _checked(group_memberships)

    # ---- Current state, read from the database ----

    def current_stewards(self) -> set[int]:
        raise NotImplementedError

    def current_memberships(self) -> dict[int, object]:
        """The user memberships, by user id."""
        raise NotImplementedError

    def grantable(self, name: str) -> bool:
        return True

    # ---- Rows of the table ----

    def rows(self) -> list[dict]:
        """The rows to render: from the submitted data after an error, from the database otherwise. Call it outside the event loop.

        A permission's ``checked`` is its own value: a steward's boxes are shown checked and locked by the template, and get it back
        when the Steward box is unchecked.
        """
        memberships = self.current_memberships()
        stewards = self.current_stewards()
        group_memberships = list(self.group_memberships.select_related('group'))
        if self.is_bound:
            member_ids = self._submitted_ids('members')
            steward_ids = self._submitted_ids('stewards') if self.can_set_stewards else stewards
            granted = {name: self._submitted_ids(name) for name in self.permissions}
            group_granted = {name: self._submitted_ids(f'group_{name}') for name in self.permissions}
            group_memberships = [m for m in group_memberships if m.pk in self._submitted_ids('groups')]
            # A locked implied box (its implying one checked) is not submitted: its own value is the stored one.
            for implied, by in AlbumMembership.IMPLIED_PERMISSIONS.items():
                if implied in self.permissions and by in self.permissions:
                    granted[implied] |= {user_id for user_id, m in memberships.items() if user_id in granted[by] and getattr(m, implied)}
                    group_granted[implied] |= {m.pk for m in group_memberships if m.pk in group_granted[by] and getattr(m, implied)}
        else:
            member_ids = stewards | set(memberships)
            steward_ids = stewards
            granted = {name: {user_id for user_id, m in memberships.items() if getattr(m, name)} for name in self.permissions}
            group_granted = {name: {m.pk for m in group_memberships if getattr(m, name)} for name in self.permissions}

        rows = []
        for user in self.fields['members'].queryset.filter(pk__in=member_ids):
            is_steward = user.pk in steward_ids
            rows.append(
                {
                    'id': user.pk,
                    'label': user_label(user),
                    'is_steward': is_steward,
                    'perms': [self._cell(name, name, user.pk in granted[name], {n for n in self.permissions if user.pk in granted[n]}) for name in self.permissions],
                }
            )
        for membership in group_memberships:
            rows.append(
                {
                    'id': membership.pk,
                    'label': membership.display_name,
                    'is_group': True,
                    'perms': [
                        self._cell(name, f'group_{name}', membership.pk in group_granted[name], {n for n in self.permissions if membership.pk in group_granted[n]})
                        for name in self.permissions
                    ],
                }
            )
        return rows

    def new_row(self) -> dict:
        """The row added by the page's script when a chip is added: ``__ID__`` is replaced by the user's id."""
        return {'id': '__ID__', 'label': '', 'is_steward': False, 'perms': [self._cell(name, name, False, set()) for name in self.permissions]}

    def _cell(self, permission: str, field_name: str, checked: bool, row_granted: set[str]) -> dict:
        """A permission box of a row: ``field_name`` is its column (``group_<permission>`` on a group's row).

        A permission implied by another one of the row (``AlbumMembership.IMPLIED_PERMISSIONS``) has ``implied_by``, the column
        of that one: while it is checked, this box is shown checked and locked (the page's script follows the changes).
        """
        implied_by = AlbumMembership.IMPLIED_PERMISSIONS.get(permission)
        if implied_by not in self.permissions:
            implied_by = None
        return {
            'name': field_name,
            'checked': checked,
            'grantable': self.grantable(permission),
            'label': AlbumMembership.PERMISSION_LABELS[permission],
            'implied_by': field_name.removesuffix(permission) + implied_by if implied_by else '',
            'implied': implied_by in row_granted,
            'implied_by_label': AlbumMembership.PERMISSION_LABELS[implied_by] if implied_by else '',
        }

    def _submitted_ids(self, name: str) -> set[int]:
        return {int(pk) for pk in self.data.getlist(name) if pk.isdigit()}

    # ---- Validation ----

    def clean(self):
        cleaned = super().clean()
        members = set(cleaned.get('members') or ())
        if self.can_set_stewards:
            # A steward is a row of the table: a checked box whose row was removed does not count.
            stewards = set(cleaned.get('stewards') or ()) & members
        else:
            # Only an admin changes the stewards: they keep their rows whatever was submitted.
            stewards = set(self.fields['members'].queryset.filter(pk__in=self.current_stewards()))
            members |= stewards
        cleaned['members'], cleaned['stewards'] = members, stewards
        return cleaned


class ProjectAccessForm(AccessForm):
    """Access to a project: the stewards (its admins) and the members, who have no permission of their own."""

    def __init__(self, *args, project: Project, **kwargs):
        self.project = project
        super().__init__(
            *args,
            users=steward_queryset(),
            group_memberships=project.memberships.filter(group__isnull=False),
            can_set_stewards=True,
            **kwargs,
        )
        if not self.is_bound:
            self.initial = {'members': sorted(self.current_stewards() | set(self.current_memberships()))}

    def current_stewards(self) -> set[int]:
        return set(self.project.stewards.values_list('pk', flat=True))

    def current_memberships(self) -> dict[int, ProjectMembership]:
        return {m.user_id: m for m in self.project.memberships.filter(user__isnull=False)}

    def clean(self):
        cleaned = super().clean()
        if not cleaned['stewards']:
            raise forms.ValidationError(_('A project needs at least one steward.'))
        return cleaned

    def save(self):
        """Applies the table. Removing someone also removes their memberships of the project's albums."""
        members, stewards = self.cleaned_data['members'], self.cleaned_data['stewards']
        self.project.stewards.set(stewards)

        memberships = self.current_memberships()
        for user in members - stewards:
            if user.pk not in memberships:
                ProjectMembership.objects.create(project=self.project, user=user)
        # A steward keeps their membership row, if any: it gives them nothing more.
        removed = set(memberships) - {user.pk for user in members}
        AlbumMembership.objects.filter(album__project=self.project, user_id__in=removed).delete()
        ProjectMembership.objects.filter(project=self.project, user_id__in=removed).delete()

        dropped_groups = self.group_memberships.exclude(pk__in=[m.pk for m in self.cleaned_data['groups']])
        AlbumMembership.objects.filter(album__project=self.project, group_id__in=dropped_groups.values('group_id')).delete()
        dropped_groups.delete()


class AlbumAccessForm(AccessForm):
    """Access to an album: its stewards (admins, every permission) and its members, with their permissions.

    A member must already be a member of the project (or of the parent album, for a sub-album). Whoever manages the members
    without being an admin neither changes the stewards nor grants a permission they do not hold (``grantable``).

    ``joins_parent_albums``: the user is a project administrator and the album a sub-album. They add any member of the
    project, who also becomes a member of the parent albums they are not a member of yet, without any permission
    (``members.join_parent_albums``); ``parent_album_names`` names those albums, root first, for the page.
    """

    permissions = AlbumMembership.GRANTABLE_PERMISSIONS

    def __init__(self, *args, album: Album, is_admin: bool, grantable: frozenset[str], joins_parent_albums: bool = False, **kwargs):
        self.album = album
        if album.series_locked:
            # No one holds them on a frozen album or a folder (access.LOCKED_DENIED): their columns are not offered.
            self.permissions = tuple(name for name in AlbumMembership.GRANTABLE_PERMISSIONS if name not in LOCKED_DENIED)
        self.allowed = grantable
        self.joins_parent_albums = joins_parent_albums and album.parent_id is not None
        self.parent_album_names = self._parent_album_names(album) if self.joins_parent_albums else []
        self.member_candidates = member_candidates(album, joins_parent_albums=self.joins_parent_albums)
        self.steward_candidates = album_steward_queryset(album.project, album)
        current = Q(pk__in=album.stewards.values('pk')) | Q(pk__in=album.memberships.filter(user__isnull=False).values('user'))
        users = steward_queryset().filter(Q(pk__in=self.member_candidates) | Q(pk__in=self.steward_candidates) | current).distinct()
        super().__init__(
            *args,
            users=users,
            group_memberships=album.memberships.filter(group__isnull=False),
            can_set_stewards=is_admin,
            **kwargs,
        )
        if not self.is_bound:
            self.initial = {'members': sorted(self.current_stewards() | set(self.current_memberships()))}

    @staticmethod
    def _parent_album_names(album: Album) -> list[str]:
        names = dict(Album.objects.filter(pk__in=album.ancestor_ids).values_list('pk', 'name'))
        return [names[pk] for pk in reversed(album.ancestor_ids) if pk in names]

    def current_stewards(self) -> set[int]:
        return set(self.album.stewards.values_list('pk', flat=True))

    def current_memberships(self) -> dict[int, AlbumMembership]:
        return {m.user_id: m for m in self.album.memberships.filter(user__isnull=False)}

    def grantable(self, name: str) -> bool:
        return name in self.allowed

    def clean(self):
        cleaned = super().clean()
        members, stewards = cleaned['members'], cleaned['stewards']
        current = self.current_stewards() | set(self.current_memberships())
        # Only the people added are checked: someone who already has access keeps it.
        new_stewards = {user for user in stewards if user.pk not in self.current_stewards()}
        not_steward_candidates = new_stewards - set(self.steward_candidates.filter(pk__in=[user.pk for user in new_stewards]))
        new_members = {user for user in members - stewards if user.pk not in current}
        not_member_candidates = new_members - set(User.objects.filter(pk__in=self.member_candidates, id__in=[user.pk for user in new_members]))
        if self.album.parent_id and not self.joins_parent_albums:
            message = _('%(name)s must first be a member of the parent album.')
        else:
            message = _('%(name)s must first be a member of the project.')
        for user in sorted(not_steward_candidates | not_member_candidates, key=user_label):
            self.add_error(None, message % {'name': user_label(user)})
        return cleaned

    @staticmethod
    def _set_permission(membership: AlbumMembership, name: str, checked: bool) -> None:
        """Set a box of the table on ``membership``. An implied permission whose implying one is held (its box locked, not
        submitted) keeps its own value. Called in the order of the columns: the implying permission is already set."""
        implied_by = AlbumMembership.IMPLIED_PERMISSIONS.get(name)
        if implied_by is not None and getattr(membership, implied_by):
            return
        setattr(membership, name, checked)

    def save(self):
        """Applies the table. Removing someone also removes their memberships of the sub-albums; adding someone, for a project
        administrator, also makes them a member of the parent albums (``joins_parent_albums``)."""
        members, stewards = self.cleaned_data['members'], self.cleaned_data['stewards']
        if self.can_set_stewards:
            self.album.stewards.set(stewards)

        granted = [name for name in self.permissions if self.grantable(name)]
        memberships = self.current_memberships()
        for user in members - stewards:
            membership = memberships.get(user.pk) or AlbumMembership(album=self.album, user=user)
            for name in granted:
                self._set_permission(membership, name, user in self.cleaned_data[name])
            membership.save()
        # A steward has every permission: their membership row, if any, is left as it is.

        if self.joins_parent_albums:
            join_parent_albums(self.album, [user.pk for user in members - stewards if user.pk not in memberships])

        descendants = self.album.descendant_ids()
        removed = set(memberships) - {user.pk for user in members}
        AlbumMembership.objects.filter(album_id__in=[self.album.pk, *descendants], user_id__in=removed).delete()

        kept = {m.pk for m in self.cleaned_data['groups']}
        for membership in self.group_memberships:
            if membership.pk in kept:
                for name in granted:
                    self._set_permission(membership, name, membership in self.cleaned_data[f'group_{name}'])
                membership.save()
            else:
                AlbumMembership.objects.filter(album_id__in=[self.album.pk, *descendants], group_id=membership.group_id).delete()
