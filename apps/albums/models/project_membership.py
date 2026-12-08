from django.conf import settings
from django.contrib.auth.models import Group
from django.db import models
from django.db.models import Q

from .project import Project


class ProjectMembership(models.Model):
    """Membership of a user (or group) in a project."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='memberships')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True)
    group = models.ForeignKey(Group, on_delete=models.CASCADE, null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(user__isnull=False, group__isnull=True) | Q(user__isnull=True, group__isnull=False),
                name='project_membership_has_user_or_group',
            ),
            models.UniqueConstraint(fields=['project', 'user'], condition=Q(user__isnull=False), name='unique_project_user_membership'),
            models.UniqueConstraint(fields=['project', 'group'], condition=Q(group__isnull=False), name='unique_project_group_membership'),
        ]

    def __str__(self) -> str:
        return f'{self.user or self.group} -> {self.project}'

    @property
    def display_name(self) -> str:
        """Raw member name, without emoji."""
        return str(self.user or self.group)

    @property
    def is_group(self) -> bool:
        return self.group_id is not None

    @property
    def initials(self) -> str:
        """First letters of first and last name for avatar."""
        name = self.display_name.strip()

        if self.is_group:
            return name[:2].upper()

        parts = name.split()
        if len(parts) >= 2:
            return (parts[0][0] + parts[-1][0]).upper()
        return name[:2].upper()
