from django.apps import AppConfig

class FGIMSConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'fg_ims'
    verbose_name = 'FG IMS'
    def ready(self):
        from . import signals  # noqa: F401
