"""The acting member's mandate, re-checked under the workspace lock (PostgreSQL).

A write door checks "may YOU" against the actor's membership before it
calls the service; the service then waits for the workspace lock. A
concurrent removal, demotion or suspension of that actor that holds the
lock commits in between. These tests make that interleaving exact:

1. T1 takes the workspace lock and strips the actor's mandate, then holds.
2. T2 sends the actor's HTTP request. The door reads the last COMMITTED
   membership (still the old one), passes, and the service blocks on the
   workspace lock; the test waits until PostgreSQL reports T2 waiting.
3. T1 commits; T2 resumes inside the lock.

T2 must be refused with the 403 the door would give now, and write nothing.

Run: ``STAPEL_WORKSPACES_TEST_DATABASE=postgres pytest -m postgres``.
"""

import threading
import time

import pytest
from django.db import connection, transaction
from django.utils import timezone

from stapel_core.comm.registry import function_registry
from stapel_core.verification import grant_verification

from stapel_workspaces import services
from stapel_workspaces.errors import (
    ERR_403_FORBIDDEN_WORKSPACE,
    ERR_403_MEMBERSHIP_SUSPENDED,
    ERR_403_MISSING_CAPABILITY,
)
from stapel_workspaces.models import (
    JoinRequest,
    JoinRequestStatus,
    Role,
    Workspace,
    WorkspaceInvitation,
    WorkspaceMember,
)

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

BASE = "/workspaces/api/workspaces/v1"


@pytest.fixture(autouse=True)
def _postgres_only():
    if connection.vendor != "postgresql":
        pytest.fail("run with STAPEL_WORKSPACES_TEST_DATABASE=postgres (marker 'postgres')")


def _user(name):
    from stapel_core.django.users.models import User

    return User.objects.create_user(
        username=name, email=f"{name}@example.com", password="testpass-1234"
    )


def _client(user):
    from rest_framework.test import APIClient

    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _join(ws, user, role):
    return WorkspaceMember.objects.create(
        workspace=ws, user=user, role=role, accepted_at=timezone.now()
    )


def _lock_waiters() -> int:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        return cursor.fetchone()[0]


def _interleave(workspace_id, revoke, act):
    """Run *revoke* under the workspace lock, *act* blocked behind it.

    Returns whatever *act* returned (or raised, as the exception object).
    """
    locked = threading.Event()
    release = threading.Event()
    failures = []
    result = {}

    def holder():
        try:
            with transaction.atomic():
                services.lock_workspace(workspace_id)
                revoke()
                locked.set()
                assert release.wait(20), "the acting request never queued"
        except Exception as exc:  # noqa: BLE001 - surfaced below
            failures.append(exc)
            locked.set()
        finally:
            connection.close()

    def actor():
        try:
            result["value"] = act()
        except Exception as exc:  # noqa: BLE001 - the outcome is the subject
            result["value"] = exc
        finally:
            connection.close()

    t1 = threading.Thread(target=holder)
    t1.start()
    assert locked.wait(20)
    t2 = threading.Thread(target=actor)
    t2.start()
    deadline = time.monotonic() + 20
    while _lock_waiters() < 1:
        assert t2.is_alive(), f"the acting request finished unblocked: {result}"
        assert time.monotonic() < deadline, "the acting request never reached the lock"
        time.sleep(0.01)
    release.set()
    t1.join(20)
    t2.join(20)
    assert not failures, failures
    return result["value"]


@pytest.fixture
def org():
    owner = _user("owner")
    ws = services.create_workspace(user=owner, name="Pine Hill", type="work")
    admin = _user("admin")
    admin_row = _join(ws, admin, Role.ADMIN)
    return ws, owner, admin, admin_row


def _remove(row, by):
    return lambda: services.remove_member(
        member=WorkspaceMember.objects.get(pk=row.pk), actor=by
    )


def _demote(row, by, role=Role.MEMBER):
    return lambda: services.change_member_role(
        member=WorkspaceMember.objects.get(pk=row.pk), new_role=role, actor=by
    )


def _suspend(row):
    return lambda: WorkspaceMember.objects.filter(pk=row.pk).update(
        suspended_at=timezone.now(), suspension_reason="manual"
    )


def _key(resp):
    return resp.json()["localizable_error"]


def test_removed_admin_cannot_invite(org):
    ws, owner, admin, admin_row = org
    resp = _interleave(
        ws.pk,
        _remove(admin_row, owner),
        lambda: _client(admin).post(
            f"{BASE}/{ws.id}/members/invite",
            {"emails": ["late@example.com"], "role": Role.MEMBER},
            format="json",
        ),
    )
    assert resp.status_code == 403, resp.content
    assert _key(resp) == ERR_403_FORBIDDEN_WORKSPACE
    assert not WorkspaceInvitation.objects.filter(email="late@example.com").exists()


def test_demoted_admin_cannot_change_a_role(org):
    ws, owner, admin, admin_row = org
    target = _user("target")
    _join(ws, target, Role.MEMBER)
    resp = _interleave(
        ws.pk,
        _demote(admin_row, owner),
        lambda: _client(admin).patch(
            f"{BASE}/{ws.id}/members/{target.pk}", {"role": Role.ADMIN}, format="json"
        ),
    )
    assert resp.status_code == 403, resp.content
    assert _key(resp) == ERR_403_MISSING_CAPABILITY
    assert WorkspaceMember.objects.get(workspace=ws, user=target).role == Role.MEMBER


def test_suspended_admin_cannot_remove_a_member(org):
    ws, owner, admin, admin_row = org
    target = _user("target")
    _join(ws, target, Role.MEMBER)
    resp = _interleave(
        ws.pk,
        _suspend(admin_row),
        lambda: _client(admin).delete(f"{BASE}/{ws.id}/members/{target.pk}"),
    )
    assert resp.status_code == 403, resp.content
    assert _key(resp) == ERR_403_MEMBERSHIP_SUSPENDED
    assert WorkspaceMember.objects.filter(workspace=ws, user=target).exists()


def test_demoted_owner_cannot_remove_another_owner(org):
    ws, owner, _admin, _admin_row = org
    second = _user("second")
    second_row = _join(ws, second, Role.OWNER)
    # A third owner, so the last-owner invariant cannot be what refuses.
    _join(ws, _user("third"), Role.OWNER)
    owner_row = WorkspaceMember.objects.get(workspace=ws, user=owner)
    resp = _interleave(
        ws.pk,
        _demote(owner_row, second, role=Role.ADMIN),
        lambda: _client(owner).delete(f"{BASE}/{ws.id}/members/{second.pk}"),
    )
    assert resp.status_code == 403, resp.content
    assert _key(resp) == ERR_403_FORBIDDEN_WORKSPACE
    second_row.refresh_from_db()
    assert second_row.role == Role.OWNER


def test_demoted_admin_cannot_approve_a_join_request(org):
    ws, owner, admin, admin_row = org
    person = _user("person")
    jr, _ = services.submit_join_request(workspace=ws, user=person, payload={})
    resp = _interleave(
        ws.pk,
        _demote(admin_row, owner),
        lambda: _client(admin).post(
            f"{BASE}/{ws.id}/join-requests/{jr.pk}/approve", {}, format="json"
        ),
    )
    assert resp.status_code == 403, resp.content
    assert _key(resp) == ERR_403_MISSING_CAPABILITY
    assert JoinRequest.objects.get(pk=jr.pk).status == JoinRequestStatus.PENDING
    assert not WorkspaceMember.objects.filter(workspace=ws, user=person).exists()


def test_removed_admin_cannot_decline_a_join_request(org):
    ws, owner, admin, admin_row = org
    person = _user("person")
    jr, _ = services.submit_join_request(workspace=ws, user=person, payload={})
    resp = _interleave(
        ws.pk,
        _remove(admin_row, owner),
        lambda: _client(admin).post(
            f"{BASE}/{ws.id}/join-requests/{jr.pk}/decline", {}, format="json"
        ),
    )
    assert resp.status_code == 403, resp.content
    assert JoinRequest.objects.get(pk=jr.pk).status == JoinRequestStatus.PENDING


def test_removed_admin_cannot_revoke_an_invitation(org):
    ws, owner, admin, admin_row = org
    (inv,) = services.invite_members(
        workspace=ws, emails=["guest@example.com"], role=Role.MEMBER, invited_by=owner
    )
    resp = _interleave(
        ws.pk,
        _remove(admin_row, owner),
        lambda: _client(admin).post(f"{BASE}/{ws.id}/invitations/{inv.pk}/revoke"),
    )
    assert resp.status_code == 403, resp.content
    inv.refresh_from_db()
    assert inv.revoked_at is None


def test_removed_admin_cannot_rotate_the_join_code(org):
    ws, owner, admin, admin_row = org
    resp = _interleave(
        ws.pk,
        _remove(admin_row, owner),
        lambda: _client(admin).post(f"{BASE}/{ws.id}/join-code/rotate"),
    )
    assert resp.status_code == 403, resp.content
    ws.refresh_from_db()
    assert ws.join_code is None


def test_a_mandate_that_survives_the_wait_still_acts(org):
    """Control: the lock wait itself refuses nothing."""
    ws, owner, admin, _admin_row = org
    bystander = _user("bystander")
    bystander_row = _join(ws, bystander, Role.MEMBER)
    resp = _interleave(
        ws.pk,
        _demote(bystander_row, owner, role=Role.VIEWER),
        lambda: _client(admin).post(
            f"{BASE}/{ws.id}/members/invite",
            {"emails": ["late@example.com"], "role": Role.MEMBER},
            format="json",
        ),
    )
    assert resp.status_code == 201, resp.content
    assert WorkspaceInvitation.objects.filter(email="late@example.com").exists()


def test_removed_admin_cannot_rename_the_workspace(org):
    ws, owner, admin, admin_row = org
    resp = _interleave(
        ws.pk,
        _remove(admin_row, owner),
        lambda: _client(admin).patch(f"{BASE}/{ws.id}", {"name": "Taken"}, format="json"),
    )
    assert resp.status_code == 403, resp.content
    assert _key(resp) == ERR_403_FORBIDDEN_WORKSPACE
    assert Workspace.objects.get(pk=ws.pk).name == "Pine Hill"


def test_demoted_admin_cannot_change_security_settings(org):
    ws, owner, admin, admin_row = org
    grant_verification(user_id=str(admin.pk), scope="sensitive", max_age=300)
    resp = _interleave(
        ws.pk,
        _demote(admin_row, owner),
        lambda: _client(admin).patch(
            f"{BASE}/{ws.id}",
            {"settings": {"security": {"connectors_allowed": False}}},
            format="json",
        ),
    )
    assert resp.status_code == 403, resp.content
    assert _key(resp) == ERR_403_MISSING_CAPABILITY
    stored = Workspace.objects.get(pk=ws.pk).settings or {}
    assert "connectors_allowed" not in stored.get("security", {})


def test_removed_admin_cannot_rename_a_member(org, monkeypatch):
    ws, owner, admin, admin_row = org
    target = _user("target")
    _join(ws, target, Role.MEMBER)
    writes = []
    monkeypatch.setattr(services, "set_profile_display_name", lambda *a: writes.append(a))
    resp = _interleave(
        ws.pk,
        _remove(admin_row, owner),
        lambda: _client(admin).patch(
            f"{BASE}/{ws.id}/members/{target.pk}/name",
            {"display_name": "Someone Else"}, format="json",
        ),
    )
    assert resp.status_code == 403, resp.content
    assert writes == []


def test_demoted_admin_cannot_reset_a_password(org):
    ws, owner, admin, admin_row = org
    target = _user("target")
    row = _join(ws, target, Role.MEMBER)
    WorkspaceMember.objects.filter(pk=row.pk).update(provisioned=True)
    grant_verification(user_id=str(admin.pk), scope="sensitive", max_age=300)
    calls = []
    function_registry.register(
        services.ADMIN_RESET_PASSWORD,
        lambda payload: calls.append(payload) or {"sessions_revoked": 0},
    )
    try:
        resp = _interleave(
            ws.pk,
            _demote(admin_row, owner),
            lambda: _client(admin).post(
                f"{BASE}/{ws.id}/members/{target.pk}/password/reset", {}, format="json"
            ),
        )
    finally:
        function_registry._providers.pop(services.ADMIN_RESET_PASSWORD, None)
        function_registry._schemas.pop(services.ADMIN_RESET_PASSWORD, None)
    assert resp.status_code == 403, resp.content
    assert _key(resp) == ERR_403_MISSING_CAPABILITY
    assert calls == []


def _wait_for_lock_waiters(count):
    deadline = time.monotonic() + 20
    while _lock_waiters() < count:
        assert time.monotonic() < deadline, f"never reached {count} lock waiters"
        time.sleep(0.01)


def test_the_mandate_reread_does_not_deadlock_a_bulk_member_update(org):
    """A role change re-checking its actor vs a bulk member UPDATE.

    T0 holds the target's row; the role change (workspace, then target)
    queues behind it; a bulk UPDATE over the workspace's members (the
    stored MFA answers being dropped, here without the workspace lock,
    as a host or an older path may) takes the actor's row and queues on
    the target too. When T0 lets go, the role change must not need the
    actor's row the bulk update holds.
    """
    ws, owner, admin, _admin_row = org
    target = _user("target")
    target_row = _join(ws, target, Role.MEMBER)
    held, release = threading.Event(), threading.Event()
    out = {}

    def holder():
        try:
            with transaction.atomic():
                WorkspaceMember.objects.select_for_update().filter(pk=target_row.pk).first()
                held.set()
                release.wait(20)
        finally:
            connection.close()

    def role_change():
        try:
            services.change_member_role(
                member=WorkspaceMember.objects.get(pk=target_row.pk),
                new_role=Role.VIEWER, actor=admin, reverify_actor=True,
            )
            out["role_change"] = "ok"
        except Exception as exc:  # noqa: BLE001 - the outcome is the subject
            out["role_change"] = repr(exc)
        finally:
            connection.close()

    def bulk_update():
        try:
            WorkspaceMember.objects.filter(workspace=ws).update(mfa_compliant=None)
            out["bulk"] = "ok"
        except Exception as exc:  # noqa: BLE001
            out["bulk"] = repr(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=holder)]
    threads[0].start()
    assert held.wait(10)
    threads.append(threading.Thread(target=role_change))
    threads[1].start()
    _wait_for_lock_waiters(1)
    threads.append(threading.Thread(target=bulk_update))
    threads[2].start()
    _wait_for_lock_waiters(2)
    release.set()
    for t in threads:
        t.join(30)
    assert out == {"role_change": "ok", "bulk": "ok"}, out
    assert WorkspaceMember.objects.get(pk=target_row.pk).role == Role.VIEWER


def test_a_patch_keeps_a_join_code_rotated_while_it_waited(org):
    """The PATCH writes onto the locked row, not the copy read before it."""
    ws, owner, admin, _admin_row = org
    rotated = {}
    resp = _interleave(
        ws.pk,
        lambda: rotated.setdefault(
            "code", services.rotate_join_code(workspace=ws, actor=owner)
        ),
        lambda: _client(admin).patch(f"{BASE}/{ws.id}", {"name": "Renamed"}, format="json"),
    )
    assert resp.status_code == 200, resp.content
    stored = Workspace.objects.get(pk=ws.pk)
    assert stored.name == "Renamed"
    assert stored.join_code == rotated["code"]


def test_a_patch_keeps_a_security_change_made_while_it_waited(org):
    ws, owner, admin, _admin_row = org

    def switch_connectors_off():
        locked = services.lock_workspace(ws.pk)
        locked.settings = {"security": {"connectors_allowed": False}}
        locked.save(update_fields=["settings"])

    resp = _interleave(
        ws.pk,
        switch_connectors_off,
        lambda: _client(admin).patch(
            f"{BASE}/{ws.id}", {"settings": {"theme": "dark"}}, format="json"
        ),
    )
    assert resp.status_code == 200, resp.content
    settings = Workspace.objects.get(pk=ws.pk).settings
    assert settings["security"] == {"connectors_allowed": False}
    assert settings["theme"] == "dark"
