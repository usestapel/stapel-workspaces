"""The deprecated ``provision_space`` alias never shadows another app's command.

Django runs the command of the app listed first in ``INSTALLED_APPS``. A host
app is put before and after this library here, and the host's parser and
``handle`` must be what runs both ways. Each order is a real process: app order
is fixed at ``django.setup()``.
"""
import io
import os
import subprocess
import sys
import uuid
import warnings

from types import SimpleNamespace

import pytest
from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command, get_commands

from stapel_workspaces.models import Workspace

ALIAS = "stapel_workspaces.management.commands.provision_space"

HOST_COMMAND = """
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Provision a host space"

    def add_arguments(self, parser):
        parser.add_argument("region")
        parser.add_argument("--size", type=int, default=1)

    def handle(self, *args, **options):
        self.stdout.write(f"host:{options['region']}:{options['size']}")
"""

HOST_CALLS_SUPER = """
from stapel_workspaces.management.commands.provision_space import Command as Base


class Command(Base):
    def handle(self, *args, **options):
        self.stdout.write("host:before")
        super().handle(*args, **options)
"""

NO_COMMAND = "HELPER = 1\n"

HOST_SUBCLASS = """
from stapel_workspaces.management.commands.provision_space import Command as Base


class Command(Base):
    help = "Provision a host space"

    def add_arguments(self, parser):
        parser.add_argument("region")
        parser.add_argument("--size", type=int, default=1)

    def handle(self, *args, **options):
        self.stdout.write(f"host:{options['region']}:{options['size']}")
"""


SETTINGS = """
from stapel_workspaces._codegen_settings import settings_kwargs

globals().update(settings_kwargs())
apps = list(INSTALLED_APPS)
INSTALLED_APPS = apps + ["hostapp"] if {library_first} else ["hostapp"] + apps
"""

ENTRY = """
import io
import sys

import django
from django.core.management import call_command, execute_from_command_line

django.setup()
if sys.argv[1] == "call_command":
    call_command(*sys.argv[2:])
elif sys.argv[1] == "preimport":
    import hostapp.management.commands.provision_space  # noqa: F401

    call_command(*sys.argv[2:])
elif sys.argv[1] == "own_stderr":
    err = io.StringIO()
    call_command(*sys.argv[2:], stderr=err)
    print("captured:", err.getvalue())
else:
    execute_from_command_line(["manage.py", *sys.argv[1:]])
"""


@pytest.fixture
def host_project(tmp_path):
    """Run a command in a project whose ``hostapp`` ships ``provision_space``."""

    def make(position, source=HOST_COMMAND):
        commands = tmp_path / "hostapp" / "management" / "commands"
        commands.mkdir(parents=True)
        for package in (tmp_path / "hostapp", commands.parent, commands):
            (package / "__init__.py").write_text("")
        if source is not None:
            (commands / "provision_space.py").write_text(source)
        (tmp_path / "host_settings.py").write_text(
            SETTINGS.format(library_first=position == "library_first")
        )
        (tmp_path / "entry.py").write_text(ENTRY)
        env = {
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "host_settings",
            "PYTHONPATH": os.pathsep.join([str(tmp_path), *sys.path]),
            # The alias's own deprecation warning is an error in every run.
            "PYTHONWARNINGS": f"error::DeprecationWarning:{ALIAS}",
        }

        def run(*argv, fails=False):
            done = subprocess.run(
                [sys.executable, str(tmp_path / "entry.py"), *argv],
                capture_output=True, text=True, env=env, timeout=120,
            )
            assert (done.returncode != 0) is fails, done.stderr
            return done

        return run

    return make


ORDERS = pytest.mark.parametrize("position", ["library_first", "host_first"])
SOURCES = pytest.mark.parametrize("source", [HOST_COMMAND, HOST_SUBCLASS], ids=["own", "built_on_alias"])


@ORDERS
@SOURCES
def test_the_host_command_runs_with_its_own_arguments(host_project, position, source):
    run = host_project(position, source)
    # --skip-checks: the suite's settings are not a deployable project.
    assert run("provision_space", "eu", "--size", "3", "--skip-checks").stdout == "host:eu:3\n"
    assert run("call_command", "provision_space", "eu").stdout == "host:eu:1\n"


@ORDERS
def test_manage_py_help_is_the_hosts(host_project, position):
    text = host_project(position)("provision_space", "--help").stdout
    assert "Provision a host space" in text and "region" in text
    assert "--owner" not in text


def test_handing_over_is_announced_on_the_commands_own_stderr(host_project):
    done = host_project("library_first")("own_stderr", "provision_space", "eu")
    assert "captured: provision_space: running the command of app 'hostapp'" in done.stdout
    assert "workspaces_provision_space" in done.stdout
    assert "running the command" not in done.stderr


@ORDERS
@SOURCES
def test_importing_the_host_module_first_changes_nothing(host_project, position, source):
    done = host_project(position, source)("preimport", "provision_space", "eu")
    assert done.stdout == "host:eu:1\n"


@ORDERS
def test_a_host_command_calling_super_is_not_told_it_is_deprecated(host_project, position):
    done = host_project(position, HOST_CALLS_SUPER)("call_command", "provision_space")
    assert done.stdout.startswith("host:before\n")
    assert "nothing to do" in done.stdout
    assert "deprecated" not in done.stderr


def test_the_warning_filter_of_these_runs_really_matches(host_project):
    done = host_project("library_first", None)("call_command", "provision_space", fails=True)
    assert "DeprecationWarning" in done.stderr


@pytest.fixture
def broken_host(tmp_path, monkeypatch, db):
    """A second app, listed after the library, whose module has no Command."""
    name = f"brokenhost_{uuid.uuid4().hex[:8]}"
    commands = tmp_path / name / "management" / "commands"
    commands.mkdir(parents=True)
    for package in (tmp_path / name, commands.parent, commands):
        (package / "__init__.py").write_text("")
    (commands / "provision_space.py").write_text(NO_COMMAND)
    monkeypatch.syspath_prepend(str(tmp_path))
    configs = [*apps.get_app_configs(), SimpleNamespace(name=name, path=str(tmp_path / name))]
    monkeypatch.setattr(apps, "get_app_configs", lambda: configs)
    get_commands.cache_clear()
    yield name
    get_commands.cache_clear()


def test_a_host_module_without_command_is_an_error_not_the_library_command(broken_host, user):
    with pytest.raises(ImproperlyConfigured, match=broken_host):
        call_command("provision_space", "--owner", user.username, "--id", str(uuid.uuid4()))
    assert not Workspace.objects.exists()


@ORDERS
def test_the_new_name_always_runs_the_library_command(host_project, position):
    done = host_project(position)("call_command", "workspaces_provision_space")
    assert "nothing to do" in done.stdout


@pytest.mark.django_db
def test_without_a_host_command_the_alias_runs_the_library_one_and_warns(user):
    ws_id = uuid.uuid4()
    out, err = io.StringIO(), io.StringIO()
    with pytest.warns(DeprecationWarning, match="workspaces_provision_space"):
        call_command("provision_space", "--owner", user.username, "--id", str(ws_id),
                     stdout=out, stderr=err)
    assert "created" in out.getvalue()
    assert Workspace.objects.get(pk=ws_id).owner_id == user.pk
    assert "deprecated" in err.getvalue() and "workspaces_provision_space" in err.getvalue()


def test_the_new_name_does_not_warn():
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        err = io.StringIO()
        call_command("workspaces_provision_space", stdout=io.StringIO(), stderr=err)
    assert err.getvalue() == ""
