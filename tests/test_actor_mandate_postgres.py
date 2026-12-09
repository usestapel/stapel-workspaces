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

from stapel_workspaces import erasure, services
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


def test_a_patch_echoing_the_old_security_block_does_not_revert_it(org):
    """An ordinary PATCH carrying the block as the door saw it keeps the new one."""
    ws, owner, admin, _admin_row = org
    Workspace.objects.filter(pk=ws.pk).update(
        settings={"security": {"connectors_allowed": True}}
    )

    def switch_connectors_off():
        locked = services.lock_workspace(ws.pk)
        locked.settings = {"security": {"connectors_allowed": False}}
        locked.save(update_fields=["settings"])

    resp = _interleave(
        ws.pk,
        switch_connectors_off,
        lambda: _client(admin).patch(
            f"{BASE}/{ws.id}",
            {"settings": {"theme": "dark", "security": {"connectors_allowed": True}}},
            format="json",
        ),
    )
    assert resp.status_code == 200, resp.content
    settings = Workspace.objects.get(pk=ws.pk).settings
    assert settings["security"] == {"connectors_allowed": False}
    assert settings["theme"] == "dark"


def test_a_patch_keeps_a_settings_key_written_while_it_waited(org):
    ws, owner, admin, _admin_row = org

    def set_theme():
        locked = services.lock_workspace(ws.pk)
        locked.settings = {"theme": "dark"}
        locked.save(update_fields=["settings"])

    resp = _interleave(
        ws.pk,
        set_theme,
        lambda: _client(admin).patch(
            f"{BASE}/{ws.id}", {"settings": {"locale": "en"}}, format="json"
        ),
    )
    assert resp.status_code == 200, resp.content
    settings = Workspace.objects.get(pk=ws.pk).settings
    assert settings["theme"] == "dark"
    assert settings["locale"] == "en"


def test_two_admins_switching_mfa_on_sweep_and_record_once(org, monkeypatch):
    """The second switch finds the policy already on under the lock: no
    second sweep, no audit line claiming it changed."""
    ws, owner, admin, _admin_row = org
    WorkspaceMember.objects.filter(workspace=ws).update(mfa_compliant=True)
    grant_verification(user_id=str(admin.pk), scope="sensitive", max_age=300)
    sweeps, recorded = [], []
    record = services.record_security_settings_change

    def recording(**kwargs):
        changed = record(**kwargs)
        recorded.append(changed)
        return changed

    monkeypatch.setattr(services, "enforce_require_mfa", lambda w: sweeps.append(w.pk))
    monkeypatch.setattr(services, "record_security_settings_change", recording)

    def first_admin_switches_on():
        locked = services.lock_workspace(ws.pk)
        locked.settings = {"security": {"require_mfa": True}}
        locked.save(update_fields=["settings"])

    resp = _interleave(
        ws.pk,
        first_admin_switches_on,
        lambda: _client(admin).patch(
            f"{BASE}/{ws.id}",
            {"settings": {"security": {"require_mfa": True}}},
            format="json",
        ),
    )
    assert resp.status_code == 200, resp.content
    assert sweeps == []
    assert recorded == [{}]


def test_lifting_suspensions_waits_for_a_membership_write(org):
    """A membership write holds the workspace and a member row, then writes
    another member row; the lift's bulk update must queue on the workspace,
    not take member rows in its own order and deadlock."""
    ws, owner, admin, _admin_row = org
    target_row = _join(ws, _user("target"), Role.MEMBER)
    held, go, out = threading.Event(), threading.Event(), {}

    def membership_write():
        try:
            with transaction.atomic():
                services.lock_workspace(ws.pk)
                WorkspaceMember.objects.select_for_update().filter(pk=target_row.pk).first()
                held.set()
                go.wait(20)
                WorkspaceMember.objects.filter(workspace=ws).exclude(
                    pk=target_row.pk
                ).update(is_preferred=False)
            out["write"] = "ok"
        except Exception as exc:  # noqa: BLE001 - the outcome is the subject
            out["write"] = repr(exc)
        finally:
            connection.close()

    def lift():
        try:
            services.lift_no_mfa_suspensions(Workspace.objects.get(pk=ws.pk))
            out["lift"] = "ok"
        except Exception as exc:  # noqa: BLE001
            out["lift"] = repr(exc)
        finally:
            connection.close()

    writer = threading.Thread(target=membership_write)
    writer.start()
    assert held.wait(10)
    lifter = threading.Thread(target=lift)
    lifter.start()
    _wait_for_lock_waiters(1)
    go.set()
    for t in (writer, lifter):
        t.join(30)
    assert out == {"write": "ok", "lift": "ok"}, out


@pytest.mark.parametrize("second", ["lift", "remove"])
def test_account_erasure_does_not_deadlock_a_membership_write(org, monkeypatch, second):
    """Erasure deletes the account's member rows, then soft-deletes the
    workspaces it owns; a lift or a removal arriving in between must queue
    on the workspace lock the erasure took first."""
    ws, owner, admin, _admin_row = org
    other = _user("other")
    _join(ws, other, Role.OWNER)
    paused, go, out = threading.Event(), threading.Event(), {}

    class _Clock:
        @staticmethod
        def now():
            paused.set()
            go.wait(20)
            return timezone.now()

    monkeypatch.setattr(erasure, "timezone", _Clock)

    def erase():
        try:
            erasure.delete_account_rows(owner.pk)
            out["erase"] = "ok"
        except Exception as exc:  # noqa: BLE001 - the outcome is the subject
            out["erase"] = repr(exc)
        finally:
            connection.close()

    def membership_write():
        try:
            if second == "lift":
                services.lift_no_mfa_suspensions(Workspace.objects.get(pk=ws.pk))
            else:
                services.remove_member(
                    member=WorkspaceMember.objects.get(workspace=ws, user=owner),
                    actor=other,
                )
            out["write"] = "ok"
        except Exception as exc:  # noqa: BLE001
            out["write"] = repr(exc)
        finally:
            connection.close()

    eraser = threading.Thread(target=erase)
    eraser.start()
    assert paused.wait(10)
    writer = threading.Thread(target=membership_write)
    writer.start()
    _wait_for_lock_waiters(1)
    go.set()
    for t in (eraser, writer):
        t.join(30)
    assert out["erase"] == "ok", out
    assert "deadlock" not in str(out).lower(), out
    assert not WorkspaceMember.objects.filter(user=owner).exists()


def test_a_user_merge_does_not_deadlock_lifting_suspensions(org, monkeypatch):
    """The merge moves the guest's member rows, then re-owns the guest's
    workspaces; a lift arriving in between queues on the workspace lock."""
    import types

    from stapel_workspaces.actions import handle_user_merged

    ws, owner, admin, _admin_row = org
    survivor = _user("survivor")
    paused, go, out = threading.Event(), threading.Event(), {}
    save = Workspace.save

    def pausing_save(self, *args, **kwargs):
        if not paused.is_set():
            paused.set()
            go.wait(20)
        return save(self, *args, **kwargs)

    monkeypatch.setattr(Workspace, "save", pausing_save)

    def merge():
        try:
            handle_user_merged(
                types.SimpleNamespace(
                    payload={"from_user_id": str(owner.pk), "into_user_id": str(survivor.pk)},
                    event_id="merge-1",
                )
            )
            out["merge"] = "ok"
        except Exception as exc:  # noqa: BLE001 - the outcome is the subject
            out["merge"] = repr(exc)
        finally:
            connection.close()

    def lift():
        try:
            services.lift_no_mfa_suspensions(Workspace.objects.get(pk=ws.pk))
            out["lift"] = "ok"
        except Exception as exc:  # noqa: BLE001
            out["lift"] = repr(exc)
        finally:
            connection.close()

    merger = threading.Thread(target=merge)
    merger.start()
    assert paused.wait(10)
    lifter = threading.Thread(target=lift)
    lifter.start()
    _wait_for_lock_waiters(1)
    go.set()
    for t in (merger, lifter):
        t.join(30)
    assert out == {"merge": "ok", "lift": "ok"}, out
    assert Workspace.objects.get(pk=ws.pk).owner_id == survivor.pk
