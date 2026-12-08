from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.core'

    def ready(self):
        from django.db.models.signals import post_delete, post_save

        from apps.core.models.announcement import Announcement
        from apps.core.services import announcements

        # Saving or deleting an announcement (in the admin) shows it at once on every pod, not a minute later.
        post_save.connect(announcements.forget, sender=Announcement, dispatch_uid='announcements-forget-on-save')
        post_delete.connect(announcements.forget, sender=Announcement, dispatch_uid='announcements-forget-on-delete')
