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

import pytest
from django.core.management import call_command

from stapel_workspaces.models import Workspace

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
import sys

import django
from django.core.management import call_command, execute_from_command_line

django.setup()
if sys.argv[1] == "call_command":
    call_command(*sys.argv[2:])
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
        (commands / "provision_space.py").write_text(source)
        (tmp_path / "host_settings.py").write_text(
            SETTINGS.format(library_first=position == "library_first")
        )
        (tmp_path / "entry.py").write_text(ENTRY)
        env = {
            **os.environ,
            "DJANGO_SETTINGS_MODULE": "host_settings",
            "PYTHONPATH": os.pathsep.join([str(tmp_path), *sys.path]),
            "PYTHONWARNINGS": "error::DeprecationWarning:stapel_workspaces.management.commands.provision_space",
        }

        def run(*argv):
            done = subprocess.run(
                [sys.executable, str(tmp_path / "entry.py"), *argv],
                capture_output=True, text=True, env=env, timeout=120,
            )
            assert done.returncode == 0, done.stderr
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


def test_handing_over_is_announced(host_project):
    notice = host_project("library_first")("call_command", "provision_space", "eu").stderr
    assert "running the command of app 'hostapp'" in notice
    assert "workspaces_provision_space" in notice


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
