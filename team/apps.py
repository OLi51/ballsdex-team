from django.apps import AppConfig


class TeamConfig(AppConfig):
    name = "team"
    dpy_package = "team.ext"

    def ready(self):
        from . import signals  # noqa: F401
