"""``manage.py workspaces_provision_space`` founds the instance's default workspace.

Under the ``instance_owner`` creation policy the instance owner IS the owner
of ``DEFAULT_WORKSPACE_ID``, so the first workspace cannot come through the
API; W002's hint sent operators to this command before it existed. Found on a
freshly generated internal-posture stand (2026-11-29): the bootstrap admin
was a guest with no workspace, and every recordings upload was refused.
"""
import io
import uuid

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from stapel_workspaces.conf import DEFAULTS
from stapel_workspaces.models import Role, Workspace, WorkspaceMember
from stapel_workspaces.services import can_create_workspace, instance_owner_ids

LIST_URL = "/workspaces/api/workspaces/v1/"


def _run(*args):
    out = io.StringIO()
    call_command("workspaces_provision_space", *args, stdout=out)
    return out.getvalue()


@pytest.mark.django_db
class TestProvisionSpace:
    def test_creates_the_default_workspace_and_makes_the_owner_instance_owner(self, user, settings):
        ws_id = uuid.uuid4()
        with override_settings(STAPEL_WORKSPACES={**DEFAULTS, "DEFAULT_WORKSPACE_ID": str(ws_id)}):
            assert "created" in _run("--owner", user.username, "--name", "Stand")
            ws = Workspace.objects.get(pk=ws_id)
            assert ws.name == "Stand" and ws.owner_id == user.pk
            assert WorkspaceMember.objects.get(workspace=ws, user=user).role == Role.OWNER
            assert instance_owner_ids() == {user.pk}
            assert can_create_workspace(user)

    def test_owner_found_by_email(self, user):
        ws_id = uuid.uuid4()
        _run("--owner", user.email.upper(), "--id", str(ws_id))
        assert Workspace.objects.get(pk=ws_id).owner_id == user.pk

    def test_idempotent_and_never_re_owns(self, user, other_user):
        ws_id = str(uuid.uuid4())
        _run("--owner", user.username, "--id", ws_id, "--name", "First")
        assert "exists" in _run("--owner", other_user.username, "--id", ws_id, "--name", "Second")
        ws = Workspace.objects.get(pk=ws_id)
        assert (ws.name, ws.owner_id) == ("First", user.pk)
        assert WorkspaceMember.objects.filter(workspace=ws).count() == 1

    def test_no_owner_is_a_no_op(self):
        assert "nothing to do" in _run()
        assert not Workspace.objects.exists()

    def test_no_id_anywhere_is_refused(self, user):
        with override_settings(STAPEL_WORKSPACES={**DEFAULTS, "DEFAULT_WORKSPACE_ID": ""}):
            with pytest.raises(CommandError, match="no workspace id"):
                _run("--owner", user.username)

    def test_unknown_owner_is_refused(self):
        with pytest.raises(CommandError, match="no account"):
            _run("--owner", "nobody", "--id", str(uuid.uuid4()))

    def test_member_sees_it_as_default(self, authed_client, user):
        ws_id = uuid.uuid4()
        with override_settings(STAPEL_WORKSPACES={**DEFAULTS, "DEFAULT_WORKSPACE_ID": str(ws_id)}):
            _run("--owner", user.username)
            assert authed_client.get(LIST_URL).json()["default_workspace_id"] == str(ws_id)
