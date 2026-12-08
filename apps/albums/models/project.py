from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils.translation import gettext_lazy as _


class ProjectQuerySet(models.QuerySet):
    def visible_to(self, user):
        """Projects the user can see: public projects, projects they steward,
        or projects they are a member of (directly or via one of their groups).

        Album-level access does not widen project visibility: a member of an
        album is always already a member of its project (membre album ⊆ membre projet).
        """
        if user.is_superuser:
            return self
        if not user.is_authenticated:
            return self.filter(public=True)

        user_groups = user.groups.all()

        return self.filter(Q(public=True) | Q(stewards=user) | Q(memberships__user=user) | Q(memberships__group__in=user_groups)).distinct()


class Project(models.Model):
    name = models.CharField(max_length=255, unique=True)
    description = models.CharField(max_length=2000, blank=True)
    public = models.BooleanField(default=False)
    ethics_number = models.CharField(max_length=50, blank=True)

    stewards = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name='stewarded_projects')

    created_at = models.DateTimeField(auto_now_add=True)
    # The last change of the project's settings: ``save()`` only.
    updated_at = models.DateTimeField(auto_now=True)
    # The last change of the series of one of its albums, or the deletion of one of its albums (apps.albums.services.activity, DB-03).
    last_activity_at = models.DateTimeField(null=True, blank=True, editable=False)

    objects = ProjectQuerySet.as_manager()

    class Meta:
        verbose_name = _('Project')
        verbose_name_plural = _('Projects')

    def __str__(self) -> str:
        return self.name

    @property
    def last_update(self):
        """The last change of the project, of its settings or of its albums' series: the "Last update" of the pages."""
        return max(filter(None, (self.updated_at, self.last_activity_at)), default=None)
