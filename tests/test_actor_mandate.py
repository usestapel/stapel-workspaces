"""The library's doors re-check the actor's mandate under the workspace lock.

The doors check "may YOU" before the service takes ``lock_workspace``. These
tests commit the actor's removal, demotion or suspension in that window
(the SQLite shape of the race; ``test_actor_mandate_postgres.py`` races
real transactions). Called the way the views call them
(``reverify_actor=True``) the services refuse with the 403 the door would
give now and write nothing. Called the way a host door acting on its own
domain authority calls them (the default), they behave as in 0.42.0.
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

BASE = "/workspaces/api/workspaces/v1"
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
            workspace=ws, emails=["x@example.com"], role=Role.MEMBER, invited_by=admin,
            reverify_actor=True,
        ))
        assert not WorkspaceInvitation.objects.filter(email="x@example.com").exists()

    def test_remove(self, org):
        ws, owner, admin, admin_row = org
        target = _join(ws, _user(), Role.MEMBER)
        admin_row.delete()
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.remove_member(
            member=target, actor=admin, reverify_actor=True
        ))
        assert WorkspaceMember.objects.filter(pk=target.pk).exists()

    def test_revoke_and_resend(self, org):
        ws, owner, admin, admin_row = org
        (inv,) = services.invite_members(
            workspace=ws, emails=["x@example.com"], role=Role.MEMBER, invited_by=owner
        )
        admin_row.delete()
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.revoke_invitation(
            invitation=inv, revoked_by=admin, reverify_actor=True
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
            workspace=ws, actor=admin, reverify_actor=True
        ))
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.disable_join_code(
            workspace=ws, actor=admin, reverify_actor=True
        ))
        ws.refresh_from_db()
        assert ws.join_code == code


class TestDemotedActor:
    def test_change_role(self, org):
        ws, owner, admin, admin_row = org
        target = _join(ws, _user(), Role.MEMBER)
        WorkspaceMember.objects.filter(pk=admin_row.pk).update(role=Role.MEMBER)
        err = _lost(ERR_403_MISSING_CAPABILITY, lambda: services.change_member_role(
            member=target, new_role=Role.ADMIN, actor=admin, reverify_actor=True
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
            join_request=jr, actor=admin, role=Role.MEMBER, reverify_actor=True
        ))
        _lost(ERR_403_MISSING_CAPABILITY, lambda: services.decline_join_request(
            join_request=jr, actor=admin, reverify_actor=True
        ))
        assert JoinRequest.objects.get(pk=jr.pk).status == JoinRequestStatus.PENDING
        assert not WorkspaceMember.objects.filter(workspace=ws, user=person).exists()

    def test_owner_demoted_to_admin_cannot_touch_an_owner(self, org):
        ws, owner, admin, admin_row = org
        second = _join(ws, _user(), Role.OWNER)
        _join(ws, _user(), Role.OWNER)
        WorkspaceMember.objects.filter(workspace=ws, user=owner).update(role=Role.ADMIN)
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.remove_member(
            member=second, actor=owner, reverify_actor=True
        ))
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.change_member_role(
            member=second, new_role=Role.ADMIN, actor=owner, reverify_actor=True
        ))
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.delete_workspace(
            workspace=ws, actor=owner, reverify_actor=True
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
                member=target, new_role=Role.ADMIN, actor=admin, reverify_actor=True
            ))
            _lost(ERR_403_ROLE_EXCEEDS_INVITER_RANK, lambda: services.invite_members(
                workspace=ws, emails=["x@example.com"], role=Role.ADMIN,
                invited_by=admin, reverify_actor=True,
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
            member=target, actor=admin, reverify_actor=True
        ))
        assert err.params == {"reason": "manual"}
        assert WorkspaceMember.objects.filter(pk=target.pk).exists()


@pytest.fixture
def mfa_says_no(db):
    calls = []

    def provider(payload):
        calls.append(payload)
        return {"has_strong_mfa": False}

    function_registry.register(services.MFA_STATUS, provider)
    yield calls
    function_registry._providers.pop(services.MFA_STATUS, None)
    function_registry._schemas.pop(services.MFA_STATUS, None)


def test_the_mfa_policy_is_read_never_enforced_under_the_lock(org, mfa_says_no, monkeypatch):
    """A refusal rolls back; a suspension letter or signal would not."""
    ws, owner, admin, admin_row = org
    letters, signals = [], []
    monkeypatch.setattr(
        services, "_send_mfa_notification", lambda *a, **kw: letters.append(a)
    )
    services.workspace_member_changed.connect(
        lambda **kw: signals.append(kw["action"]), weak=False, dispatch_uid="mandate-mfa"
    )
    try:
        # require_mfa switched on after the door admitted the admin.
        ws.settings = {"security": {"require_mfa": True}}
        ws.save(update_fields=["settings"])
        _lost(ERR_403_FORBIDDEN_WORKSPACE, lambda: services.invite_members(
            workspace=ws, emails=["x@example.com"], role=Role.MEMBER,
            invited_by=admin, reverify_actor=True,
        ))
    finally:
        services.workspace_member_changed.disconnect(dispatch_uid="mandate-mfa")
    admin_row.refresh_from_db()
    assert (letters, signals, mfa_says_no) == ([], [], [])
    assert admin_row.suspended_at is None and admin_row.mfa_compliant is None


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
        workspace=ws, username_local="jdoe", role=Role.MEMBER, provisioned_by=admin,
        reverify_actor=True,
    ))
    assert not WorkspaceMember.objects.filter(workspace=ws, user=newcomer).exists()
    assert WorkspaceProvisionOperation.objects.get().state != "completed"


@pytest.fixture
def auth_reset(db):
    calls = []

    def provider(payload):
        calls.append(payload)
        return {"sessions_revoked": 1, "first_login_policies_applied": ["password_change"]}

    function_registry.register(services.ADMIN_RESET_PASSWORD, provider)
    yield calls
    function_registry._providers.pop(services.ADMIN_RESET_PASSWORD, None)
    function_registry._schemas.pop(services.ADMIN_RESET_PASSWORD, None)


def test_a_demoted_admin_resets_no_password(org, auth_reset):
    ws, owner, admin, admin_row = org
    target = _join(ws, _user(), Role.MEMBER)
    WorkspaceMember.objects.filter(pk=admin_row.pk).update(role=Role.MEMBER)
    _lost(ERR_403_MISSING_CAPABILITY, lambda: services.reset_member_password(
        workspace=ws, member=target, reset_by=admin, password="Secret-pw-123",
        reverify_actor=True,
    ))
    assert auth_reset == []


class TestHostCallersKeepTheirAuthority:
    """The default: a host door decides with its own domain rule (0.42.0)."""

    def test_a_non_admin_host_actor_still_invites_revokes_and_declines(self, org):
        ws, owner, admin, admin_row = org
        resident = _user()
        _join(ws, resident, Role.MEMBER)
        (inv,) = services.invite_members(
            workspace=ws, emails=["kin@example.com"], role=Role.MEMBER,
            invited_by=resident,
        )
        services.revoke_invitation(invitation=inv, revoked_by=resident)
        person = _user()
        jr, _ = services.submit_join_request(workspace=ws, user=person, payload={})
        services.decline_join_request(join_request=jr, actor=resident)
        inv.refresh_from_db()
        assert inv.revoked_at is not None
        assert JoinRequest.objects.get(pk=jr.pk).status == JoinRequestStatus.DECLINED

    def test_a_request_in_a_deleted_workspace_stays_declinable(self, org):
        ws, owner, admin, _ = org
        person = _user()
        jr, _ = services.submit_join_request(workspace=ws, user=person, payload={})
        Workspace.objects.filter(pk=ws.pk).update(deleted_at=timezone.now())
        services.decline_join_request(join_request=jr, actor=admin)
        assert JoinRequest.objects.get(pk=jr.pk).status == JoinRequestStatus.DECLINED


class TestWhatStillWorks:
    def test_a_current_mandate_acts(self, org):
        ws, owner, admin, _ = org
        target = _join(ws, _user(), Role.MEMBER)
        services.change_member_role(
            member=target, new_role=Role.ADMIN, actor=admin, reverify_actor=True
        )
        target.refresh_from_db()
        assert target.role == Role.ADMIN

    def test_leaving_needs_no_mandate(self, org):
        ws, owner, admin, _ = org
        leaver = _user()
        row = _join(ws, leaver, Role.VIEWER)
        services.remove_member(member=row, actor=leaver, reverify_actor=True)
        assert not WorkspaceMember.objects.filter(pk=row.pk).exists()

    def test_a_system_write_has_no_actor_to_check(self, org):
        ws, owner, admin, _ = org
        target = _join(ws, _user(), Role.MEMBER)
        services.remove_member(member=target, actor=None, reverify_actor=True)
        assert not WorkspaceMember.objects.filter(pk=target.pk).exists()


def _demote_at_the_lock(monkeypatch, row, **changes):
    """Commit *changes* to *row* after the door's check, before the lock."""
    real = services.lock_workspace

    def lock(workspace):
        WorkspaceMember.objects.filter(pk=row.pk).update(**changes)
        return real(workspace)

    monkeypatch.setattr(services, "lock_workspace", lock)


def _client(user):
    from rest_framework.test import APIClient

    client = APIClient()
    client.force_authenticate(user=user)
    return client


class TestDoorsAnswerTheLocksVerdict:
    def test_remove(self, org, monkeypatch):
        ws, owner, admin, admin_row = org
        target = _join(ws, _user(), Role.MEMBER)
        _demote_at_the_lock(monkeypatch, admin_row, role=Role.MEMBER)
        resp = _client(admin).delete(f"{BASE}/{ws.id}/members/{target.user_id}")
        assert resp.status_code == 403, resp.content
        assert resp.json()["localizable_error"] == ERR_403_MISSING_CAPABILITY
        assert WorkspaceMember.objects.filter(pk=target.pk).exists()

    def test_workspace_rename(self, org, monkeypatch):
        ws, owner, admin, admin_row = org
        _demote_at_the_lock(monkeypatch, admin_row, role=Role.MEMBER)
        resp = _client(admin).patch(f"{BASE}/{ws.id}", {"name": "Taken"}, format="json")
        assert resp.status_code == 403, resp.content
        assert Workspace.objects.get(pk=ws.pk).name == "Acme"

    def test_member_rename(self, org, monkeypatch):
        ws, owner, admin, admin_row = org
        target = _join(ws, _user(), Role.MEMBER)
        writes = []
        monkeypatch.setattr(
            services, "set_profile_display_name", lambda *a: writes.append(a)
        )
        _demote_at_the_lock(monkeypatch, admin_row, role=Role.MEMBER)
        resp = _client(admin).patch(
            f"{BASE}/{ws.id}/members/{target.user_id}/name",
            {"display_name": "Someone Else"}, format="json",
        )
        assert resp.status_code == 403, resp.content
        assert writes == []

    def test_invitation_rename(self, org, monkeypatch):
        ws, owner, admin, admin_row = org
        (inv,) = services.invite_members(
            workspace=ws, emails=["x@example.com"], role=Role.MEMBER, invited_by=owner
        )
        monkeypatch.setattr(services, "check_display_name", lambda value: None)
        _demote_at_the_lock(monkeypatch, admin_row, role=Role.MEMBER)
        resp = _client(admin).patch(
            f"{BASE}/{ws.id}/invitations/{inv.pk}/name",
            {"display_name": "Someone Else"}, format="json",
        )
        assert resp.status_code == 403, resp.content
        inv.refresh_from_db()
        assert inv.display_name_hint == ""

    def test_workspace_delete(self, org, monkeypatch):
        ws, owner, admin, _ = org
        owner_row = WorkspaceMember.objects.get(workspace=ws, user=owner)
        _join(ws, _user(), Role.OWNER)
        _demote_at_the_lock(monkeypatch, owner_row, role=Role.ADMIN)
        resp = _client(owner).delete(f"{BASE}/{ws.id}")
        assert resp.status_code == 403, resp.content
        assert resp.json()["localizable_error"] == ERR_403_FORBIDDEN_WORKSPACE
        assert Workspace.objects.get(pk=ws.pk).deleted_at is None

    def test_invitation_resend(self, org, monkeypatch):
        ws, owner, admin, admin_row = org
        (inv,) = services.invite_members(
            workspace=ws, emails=["x@example.com"], role=Role.MEMBER, invited_by=owner
        )
        sent = timezone.now() - timezone.timedelta(days=1)
        WorkspaceInvitation.objects.filter(pk=inv.pk).update(last_sent_at=sent)
        _demote_at_the_lock(monkeypatch, admin_row, role=Role.MEMBER)
        resp = _client(admin).post(f"{BASE}/{ws.id}/invitations/{inv.pk}/resend")
        assert resp.status_code == 403, resp.content
        assert resp.json()["localizable_error"] == ERR_403_MISSING_CAPABILITY
        inv.refresh_from_db()
        assert inv.last_sent_at == sent

    def test_provision(self, org, auth_provision, monkeypatch):
        from stapel_core.verification import grant_verification

        ws, owner, admin, admin_row = org
        newcomer = _user()
        auth_provision["next_user"] = newcomer.pk
        grant_verification(user_id=str(admin.pk), scope="sensitive", max_age=300)
        _demote_at_the_lock(monkeypatch, admin_row, role=Role.MEMBER)
        resp = _client(admin).post(
            f"{BASE}/{ws.id}/members/provision",
            {"username_local": "jdoe", "role": Role.MEMBER},
            format="json",
        )
        assert resp.status_code == 403, resp.content
        assert resp.json()["localizable_error"] == ERR_403_MISSING_CAPABILITY
        assert not WorkspaceMember.objects.filter(workspace=ws, user=newcomer).exists()

    def test_join_code_delete(self, org, monkeypatch):
        ws, owner, admin, admin_row = org
        code = services.rotate_join_code(workspace=ws, actor=owner)
        _demote_at_the_lock(monkeypatch, admin_row, role=Role.MEMBER)
        resp = _client(admin).delete(f"{BASE}/{ws.id}/join-code")
        assert resp.status_code == 403, resp.content
        assert resp.json()["localizable_error"] == ERR_403_MISSING_CAPABILITY
        assert Workspace.objects.get(pk=ws.pk).join_code == code
