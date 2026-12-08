"""The Django admin of the studies and series (ADM-01): tables of hundreds of thousands of rows.

No form lists every study (``raw_id_fields``), no list counts the whole table twice (``show_full_result_count``), and the
Orthanc identifiers are read-only: they map the row to Orthanc, the source of truth. Studies and series are created by the
ingestion only. The series are searched by UID, Orthanc ID or description. The admin shows patient data: a superuser may also
search the studies by patient ID.
"""

from django.contrib import admin
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html_join
from django.utils.translation import gettext_lazy as _

from .models import Announcement, Series, Study

PER_PAGE = 50


@admin.register(Series)
class SeriesAdmin(admin.ModelAdmin):
    list_display = ('uid', 'orthanc_id', 'modality', 'description', 'study', 'date', 'instance_count', 'albums')
    list_select_related = ('study',)
    list_filter = ('modality',)
    # Each word of the query must be found in one of the fields (icontains): "ct thorax" finds the series described "Thorax CT 1mm".
    search_fields = ('uid', 'orthanc_id', 'description')
    search_help_text = _('Search by series UID, Orthanc ID or description.')
    raw_id_fields = ('study',)
    readonly_fields = ('orthanc_id', 'uid', 'instance_count', 'size_bytes', 'last_instance_at', 'counters_synced_at', 'created_at', 'updated_at')
    show_full_result_count = False
    list_per_page = PER_PAGE
    ordering = ('-pk',)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('album_set')

    @admin.display(description=_('Albums'))
    def albums(self, obj):
        return format_html_join(', ', '<a href="{}">{}</a>', ((reverse('admin:albums_album_change', args=[album.pk]), album.name) for album in obj.album_set.all())) or '—'


@admin.register(Study)
class StudyAdmin(admin.ModelAdmin):
    list_display = ('uid', 'orthanc_id', 'date', 'time', 'description')
    search_fields = ('uid', 'orthanc_id')
    readonly_fields = ('orthanc_id', 'uid', 'created_at', 'updated_at')
    date_hierarchy = 'date'
    show_full_result_count = False
    list_per_page = PER_PAGE
    ordering = ('-pk',)

    def get_search_fields(self, request):
        # A patient ID is personal data: only a superuser searches by it.
        if request.user.is_superuser:
            return (*self.search_fields, 'patient_id')
        return self.search_fields


@admin.register(Announcement)
class AnnouncementAdmin(admin.ModelAdmin):
    """The banners of the pages (FEAT-04): superusers only, as they speak to every user."""

    list_display = ('title_en', 'level', 'starts_at', 'ends_at', 'everywhere', 'dismissible', 'active', 'is_current')
    list_filter = ('level', 'active', 'everywhere')
    search_fields = ('title_en', 'title_fr', 'title_de', 'body_en')
    fieldsets = (
        (None, {'fields': ('level', 'active', 'starts_at', 'ends_at', 'everywhere', 'dismissible')}),
        (_('English'), {'fields': ('title_en', 'body_en')}),
        (_('French'), {'fields': ('title_fr', 'body_fr'), 'description': _('Empty: the English text is shown.')}),
        (_('German'), {'fields': ('title_de', 'body_de'), 'description': _('Empty: the English text is shown.')}),
    )
    list_per_page = PER_PAGE
    ordering = ('-starts_at', '-pk')

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_superuser

    @admin.display(description=_('Shown now'), boolean=True)
    def is_current(self, obj):
        now = timezone.now()
        return obj.active and obj.starts_at <= now and (obj.ends_at is None or obj.ends_at > now)
