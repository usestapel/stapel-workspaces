"""Deprecated alias of ``workspaces_provision_space``; hands over to any other app.

Django keys management commands by name and runs the app listed first in
``INSTALLED_APPS``, so a library command under a generic name switches off a
host's command of that name. This module never does: when any other installed
app ships ``provision_space``, ``Command`` is a subclass of that app's class
that only adds a one-line notice, so its parser, help and ``handle`` are what
runs, whatever the app order. Only when no other app has one does it run the
library command, with a deprecation warning. Another app's module that defines
no ``Command`` is an error: the library command never runs in its place.

``Command`` is resolved on every access (module ``__getattr__``), because the
other app's module may import this one and be only half loaded at that moment.

Kept for two minor cycles after the rename.
"""
import os
import warnings
from functools import cache
from importlib import import_module

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.core.management import find_commands
from django.core.management.base import OutputWrapper

from .workspaces_provision_space import Command as _CanonicalCommand

#: Read by ``stapel-command-lint``: not a collision with another app's command.
__stapel_defers_to_host__ = "workspaces_provision_space"

_NAME = "provision_space"
_DEPRECATION = (
    "stapel-workspaces: 'manage.py provision_space' is deprecated and will be "
    "removed; use 'manage.py workspaces_provision_space'."
)


class _AliasCommand(_CanonicalCommand):
    help = f"{_CanonicalCommand.help} (deprecated alias of workspaces_provision_space)"

    def handle(self, *args, **options):
        # A host command built on this class is not a use of the alias.
        if type(self) is _AliasCommand:
            # stacklevel=1: a warning filter can name this module.
            warnings.warn(_DEPRECATION, DeprecationWarning, stacklevel=1)
            self.stderr.write(self.style.WARNING(_DEPRECATION))
        return super().handle(*args, **options)


@cache
def _announced(app_name, command):
    """*command* plus one line, on its own stderr, saying whose it is."""

    class HandedOver(command):
        def execute(self, *args, **options):
            stderr = options.get("stderr")
            (OutputWrapper(stderr) if stderr else self.stderr).write(
                f"provision_space: running the command of app '{app_name}'; "
                "stapel-workspaces' own command is 'workspaces_provision_space'."
            )
            return super().execute(*args, **options)

    return HandedOver


def _resolve_command():
    """The class ``Command`` stands for right now."""
    own = __name__.rsplit(".management.", 1)[0]
    for app_config in apps.get_app_configs():
        if app_config.name == own:
            continue
        if _NAME not in find_commands(os.path.join(app_config.path, "management")):
            continue
        module = import_module(f"{app_config.name}.management.commands.{_NAME}")
        command = getattr(module, "Command", None)
        if command is None:
            # Half loaded: that module is importing this one to build on it.
            if getattr(module.__spec__, "_initializing", False):
                return _AliasCommand
            raise ImproperlyConfigured(
                f"{module.__name__} defines no Command class; "
                "stapel-workspaces does not run its own command in its place."
            )
        if command is _AliasCommand:  # a plain re-export of the alias
            return _AliasCommand
        return _announced(app_config.name, command)
    return _AliasCommand


def __getattr__(name):
    if name == "Command":
        return _resolve_command()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
