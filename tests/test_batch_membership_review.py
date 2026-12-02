"""Batch answers under the inputs the equivalence matrix does not reach.

``tests/test_batch_membership.py`` proves the batch helpers agree with the
single-user path over the membership state matrix. This module covers what
a matrix of distinct, well-formed lower-case ids cannot see: one user named
by several spellings, a window of :func:`permissions.members_holding` that
shifts while the MFA door suspends someone, an unreachable
``auth.mfa_status`` behind a large batch, and the 1000-id ceiling on the
Functions when payload validation is switched off.
"""
import uuid

import pytest
from django.test import override_settings
from django.utils import timezone

from stapel_core.comm import call
from stapel_core.comm.exceptions import FunctionCallError
from stapel_core.comm.registry import function_registry

from stapel_workspaces import functions, permissions, scope, services
from stapel_workspaces.models import WorkspaceMember

pytestmark = pytest.mark.django_db


def _user(name):
    from stapel_core.django.users.models import User

    tag = uuid.uuid4().hex[:6]
    return User.objects.create_user(
        username=f"{name}-{tag}", email=f"{name}-{tag}@example.com",
        password="testpass-1234",
    )


def _member(ws, user, role="member", **extra):
    return WorkspaceMember.objects.create(
        workspace=ws, user=user, role=role, accepted_at=timezone.now(), **extra,
    )


@pytest.fixture
def mfa_provider():
    """Install an ``auth.mfa_status`` provider; yields the list of asked ids."""
    asked = []
    installed = {}

    def install(answer):
        def provider(payload):
            asked.append(payload["user_id"])
            return answer(payload)

        function_registry.register(services.MFA_STATUS, provider)
        installed["yes"] = True

    yield asked, install
    function_registry._providers.pop(services.MFA_STATUS, None)
    function_registry._schemas.pop(services.MFA_STATUS, None)


def _down(payload):
    raise FunctionCallError("auth.mfa_status is down")


def test_every_spelling_of_one_id_gets_the_single_answer(user, other_user):
    ws = services.create_workspace(user=user, name="Acme", type="work")
    _member(ws, other_user, "admin")
    lower = str(other_user.pk)
    spellings = [lower, lower.upper(), other_user.pk]
    for raw in spellings:
        assert permissions.get_membership(ws.id, raw) is not None

    assert permissions.members_of(ws.id, spellings) == set(spellings)
    assert permissions.holders_of(ws.id, "members.invite", spellings) == set(spellings)
    assert scope.members_among(spellings, str(ws.id)) == set(spellings)

    ids = [lower, lower.upper()]
    many = functions.check_memberships({"workspace_id": str(ws.id), "user_ids": ids})
    caps = functions.check_capabilities(
        {"workspace_id": str(ws.id), "user_ids": ids, "capability": "members.invite"}
    )
    for raw, m, c in zip(ids, many["results"], caps["results"]):
        assert m["user_id"] == raw and c["user_id"] == raw
        single = functions.check_membership({"workspace_id": str(ws.id), "user_id": raw})
        assert {k: v for k, v in m.items() if k != "user_id"} == single
        single = functions.check_capability(
            {"workspace_id": str(ws.id), "user_id": raw, "capability": "members.invite"}
        )
        assert {k: v for k, v in c.items() if k != "user_id"} == single


def test_members_holding_does_not_skip_a_holder_when_the_door_suspends(user, mfa_provider):
    """A "no" from auth suspends the member mid-scan; the next window must
    still start right after the last row seen, not at a shifted offset."""
    asked, install = mfa_provider
    ws = services.create_workspace(user=user, name="Strict", type="work")
    ws.settings = {"security": {"require_mfa": True}}
    ws.save(update_fields=["settings"])
    WorkspaceMember.objects.filter(workspace=ws, user=user).update(mfa_compliant=True)
    refused, kept, last = _user("refused"), _user("kept"), _user("last")
    for u in (refused, kept, last):
        _member(ws, u)
    install(lambda p: {"has_strong_mfa": p["user_id"] != str(refused.pk)})

    listed = permissions.members_holding(ws.id, "workspace.view", 2)

    assert listed == [str(user.pk), str(kept.pk)]
    assert WorkspaceMember.objects.get(workspace=ws, user=refused).suspended_at is not None


def test_an_unreachable_auth_is_asked_once_per_batch_and_everyone_stays_out(
    user, mfa_provider,
):
    asked, install = mfa_provider
    install(_down)
    ws = services.create_workspace(user=user, name="Strict", type="work")
    ws.settings = {"security": {"require_mfa": True}}
    ws.save(update_fields=["settings"])
    WorkspaceMember.objects.filter(workspace=ws, user=user).update(mfa_compliant=True)
    crowd = [_user(f"m{i}") for i in range(25)]
    for u in crowd:
        _member(ws, u)
    ids = [str(u.pk) for u in crowd] + [str(user.pk)]

    for name, ask in {
        "members_of": lambda: permissions.members_of(ws.id, ids),
        "holders_of": lambda: permissions.holders_of(ws.id, "workspace.view", ids),
        "members_holding": lambda: set(permissions.members_holding(ws.id, "workspace.view", 100)),
        "check_memberships": lambda: {
            r["user_id"] for r in functions.check_memberships(
                {"workspace_id": str(ws.id), "user_ids": ids})["results"] if r["is_member"]},
        "check_capabilities": lambda: {
            r["user_id"] for r in functions.check_capabilities(
                {"workspace_id": str(ws.id), "user_ids": ids,
                 "capability": "workspace.view"})["results"] if r["allowed"]},
    }.items():
        asked.clear()
        admitted = ask()
        assert admitted == {str(user.pk)}, name  # fail closed, as single
        assert len(asked) == 1, f"{name} asked auth {len(asked)} times"
    # The single path, for one member, still says no while auth is down.
    assert permissions.get_membership(ws.id, str(crowd[0].pk)) is None


@pytest.mark.parametrize("validate", [True, False])
@pytest.mark.parametrize("name", [functions.CHECK_MEMBERSHIPS, functions.CHECK_CAPABILITIES])
def test_more_than_1000_ids_are_refused_even_without_schema_validation(user, name, validate):
    ws = services.create_workspace(user=user, name="Acme", type="work")
    payload = {"workspace_id": str(ws.id),
               "user_ids": [str(uuid.uuid4()) for _ in range(functions.BATCH_MAX_IDS + 1)]}
    if name == functions.CHECK_CAPABILITIES:
        payload["capability"] = "workspace.view"
    with override_settings(STAPEL_COMM={"VALIDATE_SCHEMAS": validate}):
        with pytest.raises(Exception) as refused:
            call(name, payload)
    assert "1000" in str(refused.value) or "maxItems" in str(refused.value) \
        or "too long" in str(refused.value)
    payload["user_ids"] = payload["user_ids"][: functions.BATCH_MAX_IDS]
    with override_settings(STAPEL_COMM={"VALIDATE_SCHEMAS": validate}):
        assert len(call(name, payload)["results"]) == functions.BATCH_MAX_IDS
