"""Batch membership and capability answers agree with the single-user path.

A scope provider fanning a message out asks "which of these users are
members" and "which hold capability X" once per message. The batch helpers
(:func:`permissions.members_of`, :func:`permissions.holders_of`,
:func:`permissions.members_holding`, the ``workspaces.check_memberships`` /
``workspaces.check_capabilities`` Functions) must give, for every id, exactly
the answer :func:`permissions.get_membership` / :func:`has_capability` gives —
and in a number of queries that does not grow with the number of ids.

``tests/test_batch_membership_postgres.py`` runs this module on PostgreSQL.
"""
import uuid
from datetime import timedelta

import pytest
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from stapel_core.comm.exceptions import FunctionCallError
from stapel_core.comm.registry import function_registry

from stapel_workspaces import functions, permissions, scope, services
from stapel_workspaces.models import (
    JoinRequest,
    WorkspaceInvitation,
    WorkspaceMember,
)

pytestmark = pytest.mark.django_db

#: A host role overlay: one product role, and the builtin member widened.
OVERLAY = {"ROLES": {
    "steward": {"rank": 150, "capabilities": ["workspace.view", "chat.*"]},
    "member": {"rank": 200, "capabilities": ["workspace.view", "members.view", "chat.post"]},
}}

CAPABILITIES = [
    "workspace.view", "members.invite", "chat.moderate", "chat.post",
    "workspace.security.manage", "nothing.at.all",
]


def _user(name):
    from stapel_core.django.users.models import User

    return User.objects.create_user(
        username=f"{name}-{uuid.uuid4().hex[:6]}",
        email=f"{name}-{uuid.uuid4().hex[:6]}@example.com",
        password="testpass-1234",
    )


def _member(ws, user, role="member", **extra):
    return WorkspaceMember.objects.create(
        workspace=ws, user=user, role=role,
        accepted_at=extra.pop("accepted_at", timezone.now()), **extra,
    )


@pytest.fixture
def mfa_down():
    """``auth.mfa_status`` raising: an unverified member stays at the door."""
    calls = []

    def provider(payload):
        calls.append(payload["user_id"])
        raise FunctionCallError("auth.mfa_status is down")

    function_registry.register(services.MFA_STATUS, provider)
    yield calls
    function_registry._providers.pop(services.MFA_STATUS, None)
    function_registry._schemas.pop(services.MFA_STATUS, None)


@pytest.fixture
def matrix(mfa_down):
    """One workspace and a person in every state the rules distinguish."""
    with override_settings(STAPEL_WORKSPACES=OVERLAY):
        owner = _user("owner")
        ws = services.create_workspace(user=owner, name="Matrix", type="work")
        people = {"owner": owner}

        people["admin"] = _user("admin")
        _member(ws, people["admin"], "admin")
        people["member"] = _user("member")
        _member(ws, people["member"], "member")
        people["viewer"] = _user("viewer")
        _member(ws, people["viewer"], "viewer")
        people["steward"] = _user("steward")  # host overlay role
        _member(ws, people["steward"], "steward")
        people["unknown_role"] = _user("unknown")  # role not in the registry
        _member(ws, people["unknown_role"], "retired")
        people["suspended"] = _user("suspended")
        _member(ws, people["suspended"], "admin",
                suspended_at=timezone.now(), suspension_reason="account_deactivated")
        people["not_accepted"] = _user("notaccepted")
        _member(ws, people["not_accepted"], "member", accepted_at=None)
        people["invited"] = _user("invited")
        WorkspaceInvitation.objects.create(
            workspace=ws, email=people["invited"].email, role="member",
            invited_by=owner, token=uuid.uuid4().hex,
            expires_at=timezone.now() + timedelta(days=7),
        )
        people["revoked"] = _user("revoked")
        WorkspaceInvitation.objects.create(
            workspace=ws, email=people["revoked"].email, role="member",
            invited_by=owner, token=uuid.uuid4().hex,
            expires_at=timezone.now() + timedelta(days=7),
            revoked_at=timezone.now(),
        )
        people["pending"] = _user("pending")
        JoinRequest.objects.create(workspace=ws, user=people["pending"], payload={})
        people["removed"] = _user("removed")
        removed = _member(ws, people["removed"], "member")
        services.remove_member(member=removed, actor=owner)
        people["inactive_account"] = _user("inactive")
        _member(ws, people["inactive_account"], "member")
        people["inactive_account"].is_active = False
        people["inactive_account"].save(update_fields=["is_active"])
        gone = _user("deleted")
        _member(ws, gone, "member")
        people["deleted_account"] = _UserRef(gone.pk)
        gone.delete()
        people["stranger"] = _user("stranger")

        other = services.create_workspace(user=_user("elsewhere"), name="Other", type="work")
        people["member_elsewhere"] = _user("elsewhere-member")
        _member(other, people["member_elsewhere"], "admin")
        yield ws, people


@pytest.fixture
def mfa_matrix(matrix):
    """The same workspace under require_mfa: the owner proven, the admin
    proven false earlier, everyone else never asked (auth is down)."""
    ws, people = matrix
    ws.settings = {"security": {"require_mfa": True}}
    ws.save(update_fields=["settings"])
    WorkspaceMember.objects.filter(workspace=ws, user=people["owner"]).update(mfa_compliant=True)
    WorkspaceMember.objects.filter(workspace=ws, user=people["viewer"]).update(mfa_compliant=True)
    return ws, people


def _ids(people):
    ids = [str(u.pk) for u in people.values()]
    return ids + [str(uuid.uuid4()), "not-a-uuid", ""]


def _single_members(ws, ids):
    out = set()
    for uid in ids:
        try:
            if permissions.get_membership(ws.id, uid) is not None:
                out.add(uid)
        except Exception:  # noqa: BLE001 - a malformed id is nobody
            pass
    return out


def _single_holders(ws, ids, cap):
    out = set()
    for uid in ids:
        try:
            if permissions.has_capability(ws.id, uid, cap):
                out.add(uid)
        except Exception:  # noqa: BLE001 - a malformed id is nobody
            pass
    return out


@pytest.mark.parametrize("fixture", ["matrix", "mfa_matrix"])
def test_members_of_equals_the_single_user_path(request, fixture):
    ws, people = request.getfixturevalue(fixture)
    with override_settings(STAPEL_WORKSPACES=OVERLAY):
        ids = _ids(people)
        batch = permissions.members_of(ws.id, ids)
        assert batch == _single_members(ws, ids)
        assert batch == scope.members_among(ids, str(ws.id))
    expected = {"owner", "admin", "member", "viewer", "steward", "unknown_role",
                "inactive_account"}
    if fixture == "mfa_matrix":
        expected = {"owner", "viewer"}
    assert batch == {str(people[k].pk) for k in expected}


@pytest.mark.parametrize("fixture", ["matrix", "mfa_matrix"])
@pytest.mark.parametrize("capability", CAPABILITIES)
def test_holders_of_equals_the_single_user_path(request, fixture, capability):
    ws, people = request.getfixturevalue(fixture)
    with override_settings(STAPEL_WORKSPACES=OVERLAY):
        ids = _ids(people)
        batch = permissions.holders_of(ws.id, capability, ids)
        assert batch == _single_holders(ws, ids, capability)
        assert batch == scope.holders_among(ids, str(ws.id), capability)
        valid = [str(u.pk) for u in people.values()]
        assert batch & set(valid) == {
            uid for uid in valid
            if scope.grants(_UserRef(uid), str(ws.id), capability)
        }


class _UserRef:
    """A user stand-in for :func:`scope.grants` (it reads ``pk`` only)."""

    is_authenticated = True
    is_anonymous = False

    def __init__(self, pk):
        self.pk = pk


def test_the_overlay_role_is_resolved_like_the_single_path(matrix):
    ws, people = matrix
    with override_settings(STAPEL_WORKSPACES=OVERLAY):
        ids = [str(u.pk) for u in people.values()]
        assert str(people["steward"].pk) in permissions.holders_of(ws.id, "chat.moderate", ids)
        assert str(people["member"].pk) in permissions.holders_of(ws.id, "chat.post", ids)
        assert str(people["member"].pk) not in permissions.holders_of(ws.id, "chat.moderate", ids)
    # Without the overlay the product role grants nothing.
    with override_settings(STAPEL_WORKSPACES={}):
        holders = permissions.holders_of(ws.id, "chat.moderate", ids)
        assert holders == {str(people["owner"].pk)}
        assert holders == _single_holders(ws, ids, "chat.moderate")


def test_a_soft_deleted_workspace_admits_nobody(matrix):
    ws, people = matrix
    ids = [str(u.pk) for u in people.values()]
    ws.deleted_at = timezone.now()
    ws.save(update_fields=["deleted_at"])
    assert permissions.members_of(ws.id, ids) == set()
    assert permissions.holders_of(ws.id, "workspace.view", ids) == set()
    assert permissions.members_holding(ws.id, "workspace.view", 50) == []


def test_mfa_door_asks_only_members_the_single_path_asks(mfa_matrix, mfa_down):
    """While auth is down the batch stops at the first unanswered call
    (everyone unverified stays out either way); it never asks about anyone
    the single path would not ask about."""
    ws, people = mfa_matrix
    ids = [str(u.pk) for u in people.values()]
    mfa_down.clear()
    permissions.members_of(ws.id, ids)
    batch_asked = list(mfa_down)
    mfa_down.clear()
    _single_members(ws, ids)
    assert len(batch_asked) == 1
    assert set(batch_asked) <= set(mfa_down)
    assert str(people["owner"].pk) not in batch_asked


def test_mfa_door_asks_each_unverified_member_once_while_auth_answers(mfa_matrix):
    ws, people = mfa_matrix
    ids = [str(u.pk) for u in people.values()]
    single_asked, batch_asked = [], []
    function_registry._providers.pop(services.MFA_STATUS, None)
    try:
        sink = batch_asked
        function_registry.register(
            services.MFA_STATUS,
            lambda p: sink.append(p["user_id"]) or {"has_strong_mfa": True},
        )
        expected = sorted(
            str(m.user_id) for m in WorkspaceMember.objects.filter(
                workspace=ws, mfa_compliant__isnull=True).active()
        )
        batch = permissions.members_of(ws.id, ids)
        assert sorted(batch_asked) == expected
        # Answers are stored: the single path now asks nobody, and agrees.
        sink = single_asked
        assert batch == _single_members(ws, ids)
        assert single_asked == []
    finally:
        function_registry._providers.pop(services.MFA_STATUS, None)


def test_an_mfa_no_from_auth_suspends_in_the_batch_as_in_the_single_path(matrix):
    ws, people = matrix
    ws.settings = {"security": {"require_mfa": True}}
    ws.save(update_fields=["settings"])
    WorkspaceMember.objects.filter(workspace=ws).exclude(
        user=people["member"]).update(mfa_compliant=True)
    function_registry._providers.pop(services.MFA_STATUS, None)  # auth answers now
    function_registry.register(services.MFA_STATUS, lambda p: {"has_strong_mfa": False})
    try:
        ids = [str(people["member"].pk), str(people["owner"].pk)]
        assert permissions.members_of(ws.id, ids) == {str(people["owner"].pk)}
        row = WorkspaceMember.objects.get(workspace=ws, user=people["member"])
        assert row.suspended_at is not None and row.mfa_compliant is False
    finally:
        function_registry._providers.pop(services.MFA_STATUS, None)


def test_ids_come_back_as_given(matrix):
    ws, people = matrix
    upper = str(people["member"].pk).upper()
    assert permissions.members_of(ws.id, [upper]) == {upper}
    assert permissions.members_of(ws.id, []) == set()
    assert permissions.members_of(ws.id, None) == set()
    assert permissions.members_of("not-a-uuid", [str(people["member"].pk)]) == set()


def test_members_holding_lists_holders_only_in_a_stable_order(matrix):
    ws, people = matrix
    with override_settings(STAPEL_WORKSPACES=OVERLAY):
        listed = permissions.members_holding(ws.id, "workspace.view", 100)
        ids = _ids(people)
        assert set(listed) == _single_holders(ws, ids, "workspace.view")
        assert len(listed) == len(set(listed))
        assert listed[0] == str(people["owner"].pk)  # oldest membership first
        assert permissions.members_holding(ws.id, "workspace.view", 2) == listed[:2]
        assert permissions.members_holding(ws.id, "workspace.view", 0) == []
        # Only the owner's "*" grants a capability no role names.
        assert permissions.members_holding(ws.id, "nothing.at.all", 10) == [str(people["owner"].pk)]
        provider = scope.WorkspaceScope()
        assert provider.members_holding(str(ws.id), "workspace.view", 100) == listed
        assert provider.members_holding("", "workspace.view", 100) == []


def test_members_holding_skips_members_the_mfa_door_turns_away(mfa_matrix):
    ws, people = mfa_matrix
    listed = permissions.members_holding(ws.id, "workspace.view", 1)
    assert listed == [str(people["owner"].pk)]
    listed = permissions.members_holding(ws.id, "workspace.view", 10)
    assert set(listed) == {str(people["owner"].pk), str(people["viewer"].pk)}


@pytest.mark.parametrize("capability", CAPABILITIES)
def test_batch_functions_answer_per_user_exactly_like_the_single_ones(matrix, capability):
    ws, people = matrix
    with override_settings(STAPEL_WORKSPACES=OVERLAY):
        ids = [str(u.pk) for u in people.values()] + [str(uuid.uuid4())]
        many = functions.check_memberships({"workspace_id": str(ws.id), "user_ids": ids})
        caps = functions.check_capabilities(
            {"workspace_id": str(ws.id), "user_ids": ids, "capability": capability}
        )
        assert [r["user_id"] for r in many["results"]] == ids
        assert [r["user_id"] for r in caps["results"]] == ids
        for uid, m, c in zip(ids, many["results"], caps["results"]):
            single = functions.check_membership({"workspace_id": str(ws.id), "user_id": uid})
            assert {k: v for k, v in m.items() if k != "user_id"} == single
            single = functions.check_capability(
                {"workspace_id": str(ws.id), "user_id": uid, "capability": capability}
            )
            assert {k: v for k, v in c.items() if k != "user_id"} == single


def test_a_repeated_id_is_answered_once(matrix):
    ws, people = matrix
    uid = str(people["member"].pk)
    many = functions.check_memberships({"workspace_id": str(ws.id), "user_ids": [uid, uid]})
    assert [r["user_id"] for r in many["results"]] == [uid]


def _count(fn):
    with CaptureQueriesContext(connection) as ctx:
        fn()
    return len(ctx.captured_queries)


@pytest.fixture
def crowd():
    """A workspace of 40 active members (no MFA policy) and a second
    workspace under require_mfa where every member is proven."""
    owner = _user("crowd-owner")
    ws = services.create_workspace(user=owner, name="Crowd", type="work")
    members = [_user(f"m{i}") for i in range(40)]
    for u in members:
        _member(ws, u, "member")
    strict = services.create_workspace(user=owner, name="Strict", type="work")
    strict.settings = {"security": {"require_mfa": True}}
    strict.save(update_fields=["settings"])
    for u in members:
        _member(strict, u, "member", mfa_compliant=True)
    WorkspaceMember.objects.filter(workspace=strict, user=owner).update(mfa_compliant=True)
    return ws, strict, [str(u.pk) for u in members]


@pytest.mark.parametrize("which", ["plain", "require_mfa"])
def test_query_count_does_not_grow_with_the_number_of_ids(crowd, which):
    ws, strict, ids = crowd
    target = ws if which == "plain" else strict
    calls = {
        "members_of": lambda n: permissions.members_of(target.id, ids[:n]),
        "holders_of": lambda n: permissions.holders_of(target.id, "workspace.view", ids[:n]),
        "members_holding": lambda n: permissions.members_holding(target.id, "workspace.view", n),
        "check_memberships": lambda n: functions.check_memberships(
            {"workspace_id": str(target.id), "user_ids": ids[:n]}),
        "check_capabilities": lambda n: functions.check_capabilities(
            {"workspace_id": str(target.id), "user_ids": ids[:n], "capability": "workspace.view"}),
    }
    for name, call in calls.items():
        few, many = _count(lambda: call(2)), _count(lambda: call(40))
        assert few == many, f"{name}: {few} queries for 2 ids, {many} for 40"
        assert many <= 2, f"{name}: {many} queries"
    # The single-user path, for the record: one query per id at least.
    assert _count(lambda: [permissions.get_membership(target.id, u) for u in ids]) >= 40
