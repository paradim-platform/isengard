"""POST data of the settings pages (``edit_project``, ``edit_album``), built from the database: the page as it is, with overrides."""

from apps.albums.models import Album, AlbumMembership, Project


def _ids(objects) -> list[int]:
    return [obj if isinstance(obj, int) else obj.pk for obj in objects]


def project_settings_data(project: Project, *, members=None, stewards=None, groups=None, **details) -> dict:
    stewards = _ids(project.stewards.all() if stewards is None else stewards)
    if members is None:
        members = stewards + list(project.memberships.filter(user__isnull=False).values_list('user_id', flat=True))
    data = {
        'name': project.name,
        'description': project.description,
        'ethics_number': project.ethics_number or '',
        'members': sorted(set(_ids(members))),
        'stewards': stewards,
        'groups': _ids(project.memberships.filter(group__isnull=False) if groups is None else groups),
    }
    if project.public:
        data['public'] = 'on'
    data.update(details)
    return data


def album_settings_data(album: Album, *, members=None, stewards=None, groups=None, permissions=None, **details) -> dict:
    """``permissions``: {user or user id: [permission, …]} replacing the users' current permissions."""
    stewards = _ids(album.stewards.all() if stewards is None else stewards)
    user_memberships = album.memberships.filter(user__isnull=False)
    if members is None:
        members = stewards + [m.user_id for m in user_memberships]
    granted = {m.user_id: [name for name in AlbumMembership.GRANTABLE_PERMISSIONS if getattr(m, name)] for m in user_memberships}
    for user, names in (permissions or {}).items():
        granted[user if isinstance(user, int) else user.pk] = list(names)
    group_memberships = album.memberships.filter(group__isnull=False)
    data = {
        'name': album.name,
        'description': album.description,
        'category': album.category,
        'curation_state': album.curation_state,
        'members': sorted(set(_ids(members))),
        'stewards': stewards,
        'groups': _ids(group_memberships if groups is None else groups),
    }
    for name in AlbumMembership.GRANTABLE_PERMISSIONS:
        data[name] = [user_id for user_id, names in granted.items() if name in names]
        data[f'group_{name}'] = [m.pk for m in group_memberships if getattr(m, name)]
    data.update(details)
    return data
