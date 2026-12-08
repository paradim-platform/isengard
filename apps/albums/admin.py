"""The Django admin of the albums, projects, memberships and tokens, and of the users and groups (ADM-01).

Built for tables of real size: no form lists every series or every user (autocompletes, raw ids, a read-only preview),
every list reads its rows' relations in the same query or one prefetch, and the counters come from one grouped query
(``album_counts``). Deleting an album or a project goes through ``services.removal``, as on the pages: the series left in no
album are deleted from Isengard (never from Orthanc), and the project's statistics are told.

The admin shows patient data (the studies' patient IDs and names, a superuser's search by patient ID): reserve it to the
people the data's governance allows.
"""

from datetime import timedelta

from asgiref.sync import async_to_sync
from django.contrib import admin, messages
from django.contrib.admin.views.main import ChangeList
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import GroupAdmin as DjangoGroupAdmin, UserAdmin as DjangoUserAdmin
from django.contrib.auth.models import Group
from django.db.models import Count
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.translation import gettext_lazy as _, ngettext

from .models import Album, AlbumMembership, FavoriteAlbum, Keyword, Project, ProjectMembership, Token, UploadJob, UserToken
from .models.token import BaseToken
from .services import removal
from .services.album_counts import attach_counts
from .services.tokens import revoke_tokens

User = get_user_model()

admin.site.site_header = _('Isengard administration')
admin.site.site_title = 'Isengard'
admin.site.index_title = _('Administration')
# The "View site" link of every admin page: back to the application.
admin.site.site_url = '/'

PER_PAGE = 50
# The series an album's admin page lists: the rest is managed in the application, on the album page.
SERIES_PREVIEW = 50
# An upload lasts minutes: a job older than this was left by a worker that died mid-upload.
ORPHAN_UPLOAD_AGE = timedelta(days=1)


class ReadOnlyInline(admin.TabularInline):
    """A list of related rows, shown and never edited from this page."""

    extra = 0
    can_delete = False
    show_change_link = True

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


# ── Projects ──────────────────────────────────────────────────────────────────


class ProjectMembershipInline(admin.TabularInline):
    model = ProjectMembership
    extra = 0
    autocomplete_fields = ('user', 'group')


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ('name', 'public', 'display_stewards', 'album_count', 'created_at', 'last_update')
    search_fields = ('name', 'description')
    list_filter = ('public',)
    autocomplete_fields = ('stewards',)
    readonly_fields = ('created_at', 'updated_at', 'last_activity_at')
    inlines = (ProjectMembershipInline,)
    list_per_page = PER_PAGE
    ordering = ('name',)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('stewards').annotate(album_count=Count('albums'))

    @admin.display(description=_('Stewards'))
    def display_stewards(self, obj):
        return ', '.join(steward.get_username() for steward in obj.stewards.all())

    @admin.display(description=_('Albums'), ordering='album_count')
    def album_count(self, obj):
        return obj.album_count

    @admin.display(description=_('Last update'))
    def last_update(self, obj):
        return obj.last_update

    def delete_model(self, request, obj):
        # As the project page does: its albums go with it, and the series no album of another project holds.
        async_to_sync(removal.delete_project)(obj)

    def delete_queryset(self, request, queryset):
        for project in queryset:
            async_to_sync(removal.delete_project)(project)


@admin.register(ProjectMembership)
class ProjectMembershipAdmin(admin.ModelAdmin):
    list_display = ('project', 'user', 'group')
    list_select_related = ('project', 'user', 'group')
    list_filter = ('project',)
    search_fields = ('project__name', 'user__username', 'user__email', 'group__name')
    autocomplete_fields = ('project', 'user', 'group')
    list_per_page = PER_PAGE
    ordering = ('project__name', 'pk')


# ── Albums ────────────────────────────────────────────────────────────────────


class FrozenFilter(admin.SimpleListFilter):
    title = _('frozen')
    parameter_name = 'frozen'

    def lookups(self, request, model_admin):
        return (('yes', _('Frozen (snapshot)')), ('no', _('Live')))

    def queryset(self, request, queryset):
        if self.value() in ('yes', 'no'):
            return queryset.filter(frozen_at__isnull=self.value() == 'no')
        return queryset


class HasParentFilter(admin.SimpleListFilter):
    title = _('level')
    parameter_name = 'level'

    def lookups(self, request, model_admin):
        return (('root', _('Root album')), ('sub', _('Sub-album')))

    def queryset(self, request, queryset):
        if self.value() in ('root', 'sub'):
            return queryset.filter(parent__isnull=self.value() == 'root')
        return queryset


class AlbumChangeList(ChangeList):
    """Sets the counters of the albums of the page, in one grouped query (``album_counts``): a counting annotation on the
    list's query would join every series of every album."""

    def get_results(self, request):
        super().get_results(request)
        self.result_list = async_to_sync(attach_counts)(list(self.result_list), sub_albums=True)


class AlbumMembershipInline(admin.TabularInline):
    model = AlbumMembership
    extra = 0
    autocomplete_fields = ('user', 'group')


@admin.register(Album)
class AlbumAdmin(admin.ModelAdmin):
    list_display = ('name', 'album_id', 'project', 'parent', 'category', 'public', 'is_frozen', 'study_count', 'series_count', 'child_album_count', 'last_update', 'open')
    list_select_related = ('project', 'parent')
    list_filter = ('project', 'category', 'curation_state', 'public', FrozenFilter, HasParentFilter)
    search_fields = ('name', 'album_id', 'project__name')
    date_hierarchy = 'created_at'
    # The filters already count the albums matching them: no second count of the whole table on top.
    show_full_result_count = False
    # The series are managed in the application (upload, copy, removal), never here: a <select> of every series would load the
    # whole table, and a change here would skip the rules of the album (frozen, inherited series, copy rights).
    exclude = ('series',)
    autocomplete_fields = ('stewards', 'keywords')
    readonly_fields = ('album_id', 'open', 'path', 'frozen_at', 'created_at', 'updated_at', 'last_ingestion_at', 'series_preview')
    inlines = (AlbumMembershipInline,)
    list_per_page = PER_PAGE
    ordering = ('project__name', 'path', 'name')

    def get_changelist(self, request, **kwargs):
        return AlbumChangeList

    def get_readonly_fields(self, request, obj=None):
        # A sub-album shows its parent's series: re-parenting it, or moving an album to another project, would change what
        # it shows and break the rule that a sub-album stays in its parent's project. Both are only chosen at creation.
        if obj is not None:
            return (*self.readonly_fields, 'parent', 'project')
        return self.readonly_fields

    @admin.display(description=_('Frozen'), boolean=True, ordering='frozen_at')
    def is_frozen(self, obj):
        return obj.is_frozen

    @admin.display(description=_('Studies'))
    def study_count(self, obj):
        return obj.study_count

    @admin.display(description=_('Series'))
    def series_count(self, obj):
        return obj.series_count

    @admin.display(description=_('Sub-albums'))
    def child_album_count(self, obj):
        return obj.child_album_count

    @admin.display(description=_('Last update'))
    def last_update(self, obj):
        return obj.last_update

    @admin.display(description=_('Album page'))
    def open(self, obj):
        if obj is None or obj.pk is None:
            return '—'
        return format_html('<a href="{}">{}</a>', reverse('album_studies', args=[obj.album_id]), _('Open'))

    @admin.display(description=_('Series (first ones)'))
    def series_preview(self, obj):
        if obj is None or obj.pk is None:
            return '—'
        series = list(obj.series.select_related('study').order_by('study__uid', 'uid')[:SERIES_PREVIEW])
        total = obj.series.count()
        rows = format_html_join(
            '',
            '<li><a href="{}">{}</a> · {} · {}</li>',
            ((reverse('admin:core_series_change', args=[s.pk]), s.uid, s.modality or '—', s.study.uid) for s in series),
        )
        more = ngettext('%(count)d series in all.', '%(count)d series in all.', total) % {'count': total}
        return format_html('<ul>{}</ul><p>{}</p>', rows, more)

    def delete_model(self, request, obj):
        # As the album page does: its sub-albums go with it, and the series no other album holds (never deleted in Orthanc).
        async_to_sync(removal.delete_album)(obj)

    def delete_queryset(self, request, queryset):
        for album in queryset.order_by('path'):
            # A sub-album may already be gone with its parent, deleted before it.
            if Album.objects.filter(pk=album.pk).exists():
                async_to_sync(removal.delete_album)(album)


@admin.register(Keyword)
class KeywordAdmin(admin.ModelAdmin):
    """The keywords of the albums (FEAT-06): renaming one renames it on every album; merging two is deleting one."""

    list_display = ('name', 'album_count')
    search_fields = ('name',)
    list_per_page = PER_PAGE

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(album_count=Count('albums'))

    @admin.display(description=_('Albums'), ordering='album_count')
    def album_count(self, obj):
        return obj.album_count


@admin.register(AlbumMembership)
class AlbumMembershipAdmin(admin.ModelAdmin):
    list_display = ('album', 'user', 'group', *AlbumMembership.GRANTABLE_PERMISSIONS)
    list_select_related = ('album', 'user', 'group')
    list_filter = ('album__project', *AlbumMembership.GRANTABLE_PERMISSIONS)
    search_fields = ('album__name', 'album__album_id', 'user__username', 'user__email', 'group__name')
    autocomplete_fields = ('album', 'user', 'group')
    list_per_page = PER_PAGE
    ordering = ('album__name', 'pk')


@admin.register(FavoriteAlbum)
class FavoriteAlbumAdmin(admin.ModelAdmin):
    list_display = ('user', 'album', 'created_at')
    list_select_related = ('user', 'album')
    search_fields = ('user__username', 'album__name', 'album__album_id')
    autocomplete_fields = ('user', 'album')
    list_per_page = PER_PAGE
    ordering = ('-created_at',)


# ── Tokens and uploads ────────────────────────────────────────────────────────


class TokenStateFilter(admin.SimpleListFilter):
    """The state of a token, computed from its status and expiration date (never stored)."""

    title = _('state')
    parameter_name = 'state'

    def lookups(self, request, model_admin):
        return BaseToken.State.choices

    def queryset(self, request, queryset):
        now = timezone.now()
        if self.value() == BaseToken.State.ACTIVE:
            return queryset.filter(status=BaseToken.Status.ACTIVE, expiration_date__gte=now)
        if self.value() == BaseToken.State.EXPIRED:
            return queryset.filter(status=BaseToken.Status.ACTIVE, expiration_date__lt=now)
        if self.value() == BaseToken.State.REVOKED:
            return queryset.filter(status=BaseToken.Status.REVOKED)
        return queryset


class TokenAdminMixin:
    """Tokens are created in the application, which shows their raw value once: the admin lists, filters and revokes them.
    Only the hash of a token is stored, and it is not shown."""

    list_filter = (TokenStateFilter,)
    actions = ('revoke',)
    exclude = ('hash_token',)
    list_per_page = PER_PAGE
    ordering = ('-created_at',)

    def has_add_permission(self, request):
        return False

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields if field.name != 'hash_token']

    @admin.display(description=_('State'))
    def state(self, obj):
        return obj.state.label

    @admin.action(description=_('Revoke the selected tokens'), permissions=('change',))
    def revoke(self, request, queryset):
        count = revoke_tokens(queryset)
        self.message_user(request, ngettext('%(count)d token revoked.', '%(count)d tokens revoked.', count) % {'count': count}, messages.SUCCESS)


@admin.register(Token)
class TokenAdmin(TokenAdminMixin, admin.ModelAdmin):
    list_display = ('description', 'album', 'created_by', 'state', 'can_read', 'can_read_metadata', 'can_write', 'expiration_date', 'last_used', 'created_at')
    list_select_related = ('album', 'created_by')
    list_filter = (TokenStateFilter, 'can_read', 'can_read_metadata', 'can_write')
    search_fields = ('description', 'album__name', 'album__album_id', 'created_by__username')


@admin.register(UserToken)
class UserTokenAdmin(TokenAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'user', 'state', 'expiration_date', 'last_used', 'created_at')
    list_select_related = ('user',)
    search_fields = ('name', 'description', 'user__username')


@admin.register(UploadJob)
class UploadJobAdmin(admin.ModelAdmin):
    list_display = ('upload_id', 'album', 'user', 'status', 'cancelled', 'processed_files', 'total_files', 'created_at')
    list_select_related = ('album', 'user')
    list_filter = ('status', 'cancelled')
    search_fields = ('upload_id', 'album__name', 'album__album_id', 'user__username')
    actions = ('delete_orphans',)
    list_per_page = PER_PAGE
    ordering = ('-created_at',)

    def has_add_permission(self, request):
        return False

    # The series it linked: a <select> of every series otherwise.
    exclude = ('added_series',)

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]

    @admin.action(description=_('Delete the selected jobs left by an interrupted upload (older than a day)'), permissions=('delete',))
    def delete_orphans(self, request, queryset):
        # Only the progress of an upload: deleting it changes nothing in the album nor in Orthanc.
        deleted, _rows = queryset.filter(created_at__lt=timezone.now() - ORPHAN_UPLOAD_AGE).delete()
        self.message_user(request, ngettext('%(count)d upload job deleted.', '%(count)d upload jobs deleted.', deleted) % {'count': deleted}, messages.SUCCESS)


# ── Users and groups ──────────────────────────────────────────────────────────


class UserProjectMembershipInline(ReadOnlyInline):
    model = ProjectMembership
    fields = ('project',)
    verbose_name_plural = _('Project memberships')


class UserAlbumMembershipInline(ReadOnlyInline):
    model = AlbumMembership
    fields = ('album', *AlbumMembership.GRANTABLE_PERMISSIONS)
    verbose_name_plural = _('Album memberships')


class UserProjectStewardInline(ReadOnlyInline):
    model = Project.stewards.through
    fields = ('project',)
    verbose_name_plural = _('Stewarded projects')
    show_change_link = False


class UserAlbumStewardInline(ReadOnlyInline):
    model = Album.stewards.through
    fields = ('album',)
    verbose_name_plural = _('Stewarded albums')
    show_change_link = False


class UserApiTokenInline(ReadOnlyInline):
    model = UserToken
    fields = ('name', 'status', 'expiration_date', 'last_used')
    verbose_name_plural = _('Personal API tokens')


class UserAlbumTokenInline(ReadOnlyInline):
    model = Token
    fk_name = 'created_by'
    fields = ('description', 'album', 'status', 'expiration_date', 'last_used')
    verbose_name_plural = _('Album tokens created')


admin.site.unregister(User)


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    """Django's user admin, with what a user can reach in Isengard: memberships, stewardships and tokens, read-only (they are
    granted in the application, which checks its rules)."""

    list_display = ('username', 'email', 'first_name', 'last_name', 'is_active', 'is_staff', 'last_login', 'sso_account')
    list_per_page = PER_PAGE
    ordering = ('username',)
    inlines = (UserProjectMembershipInline, UserAlbumMembershipInline, UserProjectStewardInline, UserAlbumStewardInline, UserApiTokenInline, UserAlbumTokenInline)
    actions = ('deactivate_and_revoke_tokens',)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('socialaccount_set')

    @admin.display(description=_('SSO account'))
    def sso_account(self, obj):
        return ', '.join(account.provider for account in obj.socialaccount_set.all()) or '—'

    @admin.action(description=_('Deactivate the selected users and revoke their tokens'), permissions=('change',))
    def deactivate_and_revoke_tokens(self, request, queryset):
        # Never oneself: the admin would lock themselves out.
        users = queryset.exclude(pk=request.user.pk)
        count = users.update(is_active=False)
        revoked = revoke_tokens(UserToken.objects.filter(user__in=users)) + revoke_tokens(Token.objects.filter(created_by__in=users))
        self.message_user(
            request,
            ngettext('%(count)d user deactivated', '%(count)d users deactivated', count) % {'count': count}
            + ', '
            + ngettext('%(count)d token revoked.', '%(count)d tokens revoked.', revoked) % {'count': revoked},
            messages.SUCCESS,
        )


class GroupMemberInline(admin.TabularInline):
    model = User.groups.through
    extra = 0
    autocomplete_fields = ('user',)
    verbose_name = _('Member')
    verbose_name_plural = _('Members')


admin.site.unregister(Group)


@admin.register(Group)
class GroupAdmin(DjangoGroupAdmin):
    list_display = ('name', 'member_count')
    inlines = (GroupMemberInline,)
    list_per_page = PER_PAGE
    ordering = ('name',)

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(member_count=Count('user'))

    @admin.display(description=_('Members'), ordering='member_count')
    def member_count(self, obj):
        return obj.member_count
