"""Every membership write re-checks the actor's mandate under the workspace lock.

The doors check "may YOU" before the service takes ``lock_workspace``. These
tests commit the actor's removal, demotion or suspension in that window
(the SQLite shape of the race; ``test_actor_mandate_postgres.py`` races
real transactions) and call the service with the stale actor: the write is
refused with the 403 the door would give now, and nothing is written.
"""

import uuid

import pytest
from django.test import override_settings
from django.utils import timezone

from stapel_core.comm.registry import function_registry
from stapel_core.django.users.models import User

from stapel_workspaces import services
from stapel_workspaces.errors import (
    ERR_403_FORBIDDEN_WORKSPACE,
    ERR_403_MEMBERSHIP_SUSPENDED,
    ERR_403_MISSING_CAPABILITY,
    ERR_403_ROLE_EXCEEDS_INVITER_RANK,
)
from stapel_workspaces.models import (
    JoinRequest,
    JoinRequestStatus,
    Role,
    Workspace,
    WorkspaceInvitation,
    WorkspaceMember,
    WorkspaceProvisionOperation,
)

MANAGER = {"ROLES": {"manager": {"rank": 250, "capabilities": [
    "workspace.view", "members.view", "members.invite", "members.role.change",
    "members.remove",
]}}}


def _user():
    return User.objects.create_user(
        username=f"u-{uuid.uuid4().hex[:8]}", email=f"{uuid.uuid4().hex[:8]}@example.com",
    )


def _join(ws, user, role):
    return WorkspaceMember.objects.create(
        workspace=ws, user=user, role=role, accepted_at=timezone.now()
    )


@pytest.fixture
def org(db):
    owner = _user()
    ws = services.create_workspace(user=owner, name="Acme")
    admin = _user()
    admin_row = _join(ws, admin, Role.ADMIN)
    return ws, owner, admin, admin_row


def _lost(key, call):
    with pytest.raises(services.ActorMandateLost) as caught:
        call()
    assert caught.value.error_key == key
    return caught.value


class TestRemovedActor:
    def test_invite(self, org):
        ws, owner, admin, admin_row = org
        admin_row.delete()
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.invite_members(
            workspace=ws, emails=["x@example.com"], role=Role.MEMBER, invited_by=admin
        ))
        assert not WorkspaceInvitation.objects.filter(email="x@example.com").exists()

    def test_remove(self, org):
        ws, owner, admin, admin_row = org
        target = _join(ws, _user(), Role.MEMBER)
        admin_row.delete()
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.remove_member(
            member=target, actor=admin
        ))
        assert WorkspaceMember.objects.filter(pk=target.pk).exists()

    def test_revoke_and_resend(self, org):
        ws, owner, admin, admin_row = org
        (inv,) = services.invite_members(
            workspace=ws, emails=["x@example.com"], role=Role.MEMBER, invited_by=owner
        )
        admin_row.delete()
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.revoke_invitation(
            invitation=inv, revoked_by=admin
        ))
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.resend_invitation(
            invitation=inv, actor=admin
        ))
        inv.refresh_from_db()
        assert inv.revoked_at is None

    def test_join_code(self, org):
        ws, owner, admin, admin_row = org
        code = services.rotate_join_code(workspace=ws, actor=owner)
        admin_row.delete()
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.rotate_join_code(
            workspace=ws, actor=admin
        ))
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.disable_join_code(
            workspace=ws, actor=admin
        ))
        ws.refresh_from_db()
        assert ws.join_code == code


class TestDemotedActor:
    def test_change_role(self, org):
        ws, owner, admin, admin_row = org
        target = _join(ws, _user(), Role.MEMBER)
        WorkspaceMember.objects.filter(pk=admin_row.pk).update(role=Role.MEMBER)
        err = _lost(ERR_403_MISSING_CAPABILITY, lambda: services.change_member_role(
            member=target, new_role=Role.ADMIN, actor=admin
        ))
        assert err.params == {"capability": "members.role.change"}
        target.refresh_from_db()
        assert target.role == Role.MEMBER

    def test_approve_and_decline(self, org):
        ws, owner, admin, admin_row = org
        person = _user()
        jr, _ = services.submit_join_request(workspace=ws, user=person, payload={})
        WorkspaceMember.objects.filter(pk=admin_row.pk).update(role=Role.MEMBER)
        _lost(ERR_403_MISSING_CAPABILITY, lambda: services.approve_join_request(
            join_request=jr, actor=admin, role=Role.MEMBER
        ))
        _lost(ERR_403_MISSING_CAPABILITY, lambda: services.decline_join_request(
            join_request=jr, actor=admin
        ))
        assert JoinRequest.objects.get(pk=jr.pk).status == JoinRequestStatus.PENDING
        assert not WorkspaceMember.objects.filter(workspace=ws, user=person).exists()

    def test_owner_demoted_to_admin_cannot_touch_an_owner(self, org):
        ws, owner, admin, admin_row = org
        second = _join(ws, _user(), Role.OWNER)
        _join(ws, _user(), Role.OWNER)
        WorkspaceMember.objects.filter(workspace=ws, user=owner).update(role=Role.ADMIN)
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.remove_member(
            member=second, actor=owner
        ))
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.change_member_role(
            member=second, new_role=Role.ADMIN, actor=owner
        ))
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.delete_workspace(
            workspace=ws, actor=owner
        ))
        second.refresh_from_db()
        assert second.role == Role.OWNER
        assert Workspace.objects.get(pk=ws.pk).deleted_at is None

    def test_rank_is_rechecked_too(self, org):
        """Demoted to a lower role that still carries the capability."""
        ws, owner, admin, admin_row = org
        target = _join(ws, _user(), Role.MEMBER)
        with override_settings(STAPEL_WORKSPACES=MANAGER):
            WorkspaceMember.objects.filter(pk=admin_row.pk).update(role="manager")
            _lost(ERR_403_ROLE_EXCEEDS_INVITER_RANK, lambda: services.change_member_role(
                member=target, new_role=Role.ADMIN, actor=admin
            ))
            _lost(ERR_403_ROLE_EXCEEDS_INVITER_RANK, lambda: services.invite_members(
                workspace=ws, emails=["x@example.com"], role=Role.ADMIN, invited_by=admin
            ))
        target.refresh_from_db()
        assert target.role == Role.MEMBER


class TestSuspendedActor:
    def test_remove(self, org):
        ws, owner, admin, admin_row = org
        target = _join(ws, _user(), Role.MEMBER)
        WorkspaceMember.objects.filter(pk=admin_row.pk).update(
            suspended_at=timezone.now(), suspension_reason="manual"
        )
        err = _lost(ERR_403_MEMBERSHIP_SUSPENDED, lambda: services.remove_member(
            member=target, actor=admin
        ))
        assert err.params == {"reason": "manual"}
        assert WorkspaceMember.objects.filter(pk=target.pk).exists()


@pytest.fixture
def auth_provision(db):
    state = {"next_user": None}

    def provider(payload):
        return {"user_id": str(state["next_user"]), "generated_password": "pw-1"}

    function_registry.register(services.PROVISION_USER, provider)
    yield state
    function_registry._providers.pop(services.PROVISION_USER, None)
    function_registry._schemas.pop(services.PROVISION_USER, None)


def test_a_provisioner_who_lost_the_mandate_adds_no_member(org, auth_provision):
    ws, owner, admin, admin_row = org
    newcomer = _user()
    auth_provision["next_user"] = newcomer.pk
    admin_row.delete()
    _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.provision_member(
        workspace=ws, username_local="jdoe", role=Role.MEMBER, provisioned_by=admin
    ))
    assert not WorkspaceMember.objects.filter(workspace=ws, user=newcomer).exists()
    # The saga recorded the failure (and would refund a charge).
    assert WorkspaceProvisionOperation.objects.get().state != "completed"


class TestWhatStillWorks:
    def test_a_current_mandate_acts(self, org):
        ws, owner, admin, _ = org
        target = _join(ws, _user(), Role.MEMBER)
        services.change_member_role(member=target, new_role=Role.ADMIN, actor=admin)
        target.refresh_from_db()
        assert target.role == Role.ADMIN

    def test_leaving_needs_no_mandate(self, org):
        ws, owner, admin, _ = org
        leaver = _user()
        row = _join(ws, leaver, Role.VIEWER)
        services.remove_member(member=row, actor=leaver)
        assert not WorkspaceMember.objects.filter(pk=row.pk).exists()

    def test_a_system_write_has_no_actor_to_check(self, org):
        ws, owner, admin, _ = org
        target = _join(ws, _user(), Role.MEMBER)
        services.remove_member(member=target, actor=None)
        assert not WorkspaceMember.objects.filter(pk=target.pk).exists()


def test_the_door_answers_the_403_of_the_lock(org, api_client, monkeypatch):
    """The view renders the lock's verdict, not a 500."""
    ws, owner, admin, admin_row = org
    target = _join(ws, _user(), Role.MEMBER)
    api_client.force_authenticate(user=admin)
    real = services.lock_workspace

    def demote_then_lock(workspace):
        # The demotion commits after the door's check, before the lock.
        WorkspaceMember.objects.filter(pk=admin_row.pk).update(role=Role.MEMBER)
        return real(workspace)

    monkeypatch.setattr(services, "lock_workspace", demote_then_lock)
    resp = api_client.delete(f"/workspaces/api/workspaces/v1/{ws.id}/members/{target.user_id}")
    assert resp.status_code == 403, resp.content
    assert resp.json()["localizable_error"] == ERR_403_MISSING_CAPABILITY
    assert WorkspaceMember.objects.filter(pk=target.pk).exists()
