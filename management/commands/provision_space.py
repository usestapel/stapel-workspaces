"""Deprecated alias of ``workspaces_provision_space``; hands over to any other app.

Django keys management commands by name and runs the app listed first in
``INSTALLED_APPS``, so a library command under a generic name switches off a
host's command of that name. This module never does: when any other installed
app ships ``provision_space``, ``Command`` IS that app's class, so its parser,
help and ``handle`` are what runs, whatever the app order. Only when no other
app has one does it run the library command, with a deprecation warning.

To be removed no earlier than two minor releases after the rename.
"""
import os
import sys
import warnings
from importlib import import_module

from django.apps import apps
from django.core.management import find_commands

from .workspaces_provision_space import Command as _CanonicalCommand

#: Read by ``stapel-command-lint``: not a collision with another app's command.
__stapel_defers_to_host__ = "workspaces_provision_space"

_NAME = "provision_space"
_DEPRECATION = (
    "stapel-workspaces: 'manage.py provision_space' is deprecated and will be "
    "removed; use 'manage.py workspaces_provision_space'."
)


class Command(_CanonicalCommand):
    help = f"{_CanonicalCommand.help} (deprecated alias of workspaces_provision_space)"

    def handle(self, *args, **options):
        # A host command built on this class is not a use of the alias.
        if type(self) is _AliasCommand:
            warnings.warn(_DEPRECATION, DeprecationWarning, stacklevel=2)
            self.stderr.write(self.style.WARNING(_DEPRECATION))
        return super().handle(*args, **options)


_AliasCommand = Command


def _other_apps_command():
    """(app name, Command class) of the first other app shipping this name."""
    own = __name__.rsplit(".management.", 1)[0]
    for app_config in apps.get_app_configs():
        if app_config.name == own:
            continue
        if _NAME not in find_commands(os.path.join(app_config.path, "management")):
            continue
        module = import_module(f"{app_config.name}.management.commands.{_NAME}")
        # No Command yet means that module is the one importing this one (a
        # host command built on the alias): Django is loading it, not us.
        command = getattr(module, "Command", None)
        return None if command is None else (app_config.name, command)
    return None


_other = _other_apps_command()
if _other is not None:
    sys.stderr.write(
        f"provision_space: running the command of app '{_other[0]}'; "
        "stapel-workspaces' own command is 'workspaces_provision_space'.\n"
    )
    Command = _other[1]
