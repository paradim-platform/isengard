from django.apps import AppConfig


class ExternalViewerConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.external_viewer'
    verbose_name = 'External viewer launch'

    def ready(self):
        from apps.external_viewer import checks  # noqa: F401 (registers the system checks)
