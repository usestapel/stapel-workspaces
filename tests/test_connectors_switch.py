"""``settings.security.connectors_allowed``: the per-workspace connectors switch.

A workspace may refuse requests that a connected third-party application
makes on a member's behalf. The switch is stored here; the consumer-side
lookups in stapel-core read it from the internal answers, treating ``false``
as "not a member" for such a request and an answer WITHOUT the field as no
verdict. So the field must be at the top level of every per-(workspace,
user) answer, always, member or not — the walker test below fails if any
shape loses it.
"""
import uuid

import pytest
from django.test import override_settings
from django.utils import timezone

from stapel_core import eventstore
from stapel_core.verification import grant_verification

from stapel_workspaces import functions, services
from stapel_workspaces.errors import ERR_403_MISSING_CAPABILITY
from stapel_workspaces.models import AuditAction, Workspace, WorkspaceMember

pytestmark = pytest.mark.django_db

BASE = "/workspaces/api/workspaces/v1"
SERVICE_KEY = "test-service-key"
EDITOR = {"ROLES": {"editor": {"rank": 250, "capabilities": [
    "workspace.view", "workspace.update",
]}}}

service_settings = override_settings(
    MIDDLEWARE=["stapel_core.django.jwt.middleware.ServiceAPIKeyMiddleware"],
    SERVICE_API_KEY=SERVICE_KEY,
)


def _switch(ws, value):
    ws.settings = {**(ws.settings or {}), "security": {"connectors_allowed": value}}
    ws.save(update_fields=["settings"])


def _member(ws, user, role="member"):
    return WorkspaceMember.objects.create(
        workspace=ws, user=user, role=role, accepted_at=timezone.now()
    )


def _internal(api_client, ws_id, user_id):
    with service_settings:
        return api_client.get(
            f"{BASE}/internal/{ws_id}/members/{user_id}", HTTP_X_API_KEY=SERVICE_KEY
        )


def _answers(api_client, ws, member_id, stranger_id):
    """Every per-(workspace, user) answer shape the consumer lookups read,
    for a member and for a non-member, keyed by where it came from."""
    wid = str(ws.id)
    shapes = {}
    for who, uid in (("member", member_id), ("non_member", stranger_id)):
        uid = str(uid)
        shapes[f"check_membership/{who}"] = functions.check_membership(
            {"workspace_id": wid, "user_id": uid})
        shapes[f"check_capability/{who}/held"] = functions.check_capability(
            {"workspace_id": wid, "user_id": uid, "capability": "workspace.view"})
        shapes[f"check_capability/{who}/not_held"] = functions.check_capability(
            {"workspace_id": wid, "user_id": uid, "capability": "members.invite"})
        resp = _internal(api_client, wid, uid)
        assert resp.status_code == (200 if who == "member" else 404), resp.content
        shapes[f"internal_http/{who}"] = resp.json()
    many = functions.check_memberships(
        {"workspace_id": wid, "user_ids": [str(member_id), str(stranger_id)]})
    caps = functions.check_capabilities(
        {"workspace_id": wid, "user_ids": [str(member_id), str(stranger_id)],
         "capability": "workspace.view"})
    empty = functions.check_memberships({"workspace_id": wid, "user_ids": []})
    shapes["check_memberships/top"] = many
    shapes["check_memberships/empty"] = empty
    shapes["check_capabilities/top"] = caps
    for i, item in enumerate(many["results"]):
        shapes[f"check_memberships/results[{i}]"] = item
    for i, item in enumerate(caps["results"]):
        shapes[f"check_capabilities/results[{i}]"] = item
    return shapes


@pytest.fixture
def org(user, other_user):
    ws = services.create_workspace(user=user, name="Acme", type="work")
    _member(ws, other_user)
    return ws


def test_switch_default_allows(api_client, user, other_user, org):
    stranger = uuid.uuid4()
    assert services.security_settings_for(org).connectors_allowed is True
    assert services.connectors_allowed_for(org) is True
    assert services.connectors_allowed_for(org.id) is True
    for where, answer in _answers(api_client, org, other_user.pk, stranger).items():
        assert answer["connectors_allowed"] is True, where
    api_client.force_authenticate(user=user)
    items = api_client.get(f"{BASE}/").json()["workspaces"]
    assert items and all(w["connectors_allowed"] is True for w in items)
    detail = api_client.get(f"{BASE}/{org.id}").json()
    assert detail["connectors_allowed"] is True
    listed = functions.user_workspaces({"user_id": str(user.pk)})["workspaces"]
    assert listed and all(w["connectors_allowed"] is True for w in listed)
    # An id naming no workspace has no switch to read.
    assert services.connectors_allowed_for(uuid.uuid4()) is True
    assert services.connectors_allowed_for("not-a-uuid") is True


@pytest.mark.parametrize("value", [True, False])
def test_every_internal_answer_shape_carries_the_field(api_client, other_user, org, value):
    """The walker: a shape without the field reads as no verdict downstream."""
    _switch(org, value)
    shapes = _answers(api_client, org, other_user.pk, uuid.uuid4())
    missing = [where for where, answer in shapes.items() if "connectors_allowed" not in answer]
    assert not missing, f"connectors_allowed missing from {missing}"
    for where, answer in shapes.items():
        assert answer["connectors_allowed"] is value, where
    # The verdicts themselves do not move with the switch.
    assert shapes["check_membership/member"]["is_member"] is True
    assert shapes["check_membership/non_member"]["is_member"] is False
    assert shapes["check_capability/member/held"]["allowed"] is True


@pytest.mark.parametrize("value", [True, False])
def test_internal_membership_answers_carry_the_switch(api_client, other_user, org, value):
    _switch(org, value)
    member = _internal(api_client, org.id, other_user.pk)
    assert member.status_code == 200
    assert member.json()["connectors_allowed"] is value
    assert member.json()["role"] == "member"
    stranger = _internal(api_client, org.id, uuid.uuid4())
    assert stranger.status_code == 404
    assert stranger.json()["connectors_allowed"] is value
    nowhere = _internal(api_client, uuid.uuid4(), other_user.pk)
    assert nowhere.status_code == 404
    assert nowhere.json()["connectors_allowed"] is True


@pytest.mark.parametrize("value", [True, False])
def test_internal_capability_answers_carry_the_switch(other_user, org, value):
    _switch(org, value)
    wid = str(org.id)
    held = functions.check_capability(
        {"workspace_id": wid, "user_id": str(other_user.pk), "capability": "workspace.view"})
    assert held == {"allowed": True, "role": "member", "connectors_allowed": value}
    not_held = functions.check_capability(
        {"workspace_id": wid, "user_id": str(other_user.pk), "capability": "members.invite"})
    assert not_held == {"allowed": False, "role": "member", "connectors_allowed": value}
    stranger = functions.check_capability(
        {"workspace_id": wid, "user_id": str(uuid.uuid4()), "capability": "workspace.view"})
    assert stranger == {"allowed": False, "role": None, "connectors_allowed": value}


def _patch(client, ws, settings):
    return client.patch(f"{BASE}/{ws.id}", {"settings": settings}, format="json")


def _stored(ws):
    return Workspace.objects.get(pk=ws.pk).settings.get("security", {})


def test_switch_needs_capability_and_step_up(api_client, user, other_user, org, monkeypatch):
    emitted = []
    monkeypatch.setattr(services, "emit", lambda *a, **k: emitted.append((a, k)))
    WorkspaceMember.objects.filter(workspace=org, user=other_user).update(role="editor")
    active_before = WorkspaceMember.objects.filter(workspace=org).active().count()

    # workspace.update alone does not reach the security block.
    with override_settings(STAPEL_WORKSPACES=EDITOR):
        api_client.force_authenticate(user=other_user)
        resp = _patch(api_client, org, {"security": {"connectors_allowed": False}})
    assert resp.status_code == 403
    assert resp.json()["localizable_error"] == ERR_403_MISSING_CAPABILITY
    assert "connectors_allowed" not in _stored(org)

    # The owner holds workspace.security.manage, and still needs the step-up.
    api_client.force_authenticate(user=user)
    resp = _patch(api_client, org, {"security": {"connectors_allowed": False}})
    assert resp.status_code == 403
    assert resp.json()["verification"]["scope"] == "sensitive"
    assert "connectors_allowed" not in _stored(org)

    # Not a boolean: refused like require_mfa.
    grant_verification(user_id=str(user.pk), scope="sensitive", max_age=300)
    resp = _patch(api_client, org, {"security": {"connectors_allowed": "no"}})
    assert resp.status_code == 400
    assert "error.400.field.invalid" in resp.content.decode()
    assert "connectors_allowed" not in _stored(org)

    resp = _patch(api_client, org, {"security": {"connectors_allowed": False}})
    assert resp.status_code == 200, resp.content
    assert resp.json()["connectors_allowed"] is False
    assert _stored(org) == {"connectors_allowed": False}

    # One audit line naming the actor and the change; nothing emitted,
    # nobody's membership touched.
    lines = [
        e.payload for e in eventstore.query(
            "workspace.audit",
            filters={"workspace_id": str(org.id),
                     "action": str(AuditAction.SECURITY_SETTINGS_CHANGED)},
            limit=10,
        )
    ]
    assert len(lines) == 1
    assert lines[0]["actor_id"] == str(user.pk)
    assert lines[0]["metadata"]["changed"] == {"connectors_allowed": [None, False]}
    assert emitted == []
    assert WorkspaceMember.objects.filter(workspace=org).active().count() == active_before

    # Back on, then removed (null removes a key... but a security key must be
    # a boolean, so switching back is an explicit true).
    resp = _patch(api_client, org, {"security": {"connectors_allowed": True}})
    assert resp.status_code == 200, resp.content
    assert resp.json()["connectors_allowed"] is True


def test_the_switch_applies_to_a_personal_workspace(api_client, user):
    personal = services.ensure_personal_workspace(user)
    api_client.force_authenticate(user=user)
    grant_verification(user_id=str(user.pk), scope="sensitive", max_age=300)
    resp = _patch(api_client, personal, {"security": {"connectors_allowed": False}})
    assert resp.status_code == 200, resp.content
    assert functions.check_membership(
        {"workspace_id": str(personal.id), "user_id": str(user.pk)}
    )["connectors_allowed"] is False


def test_list_flags_switched_off(api_client, user):
    on = services.create_workspace(user=user, name="On", type="work")
    off = services.create_workspace(user=user, name="Off", type="work")
    _switch(off, False)
    api_client.force_authenticate(user=user)
    items = {w["id"]: w for w in api_client.get(f"{BASE}/").json()["workspaces"]}
    assert items[str(off.id)]["connectors_allowed"] is False  # listed, flagged
    assert items[str(on.id)]["connectors_allowed"] is True
    listed = {w["id"]: w for w in functions.user_workspaces({"user_id": str(user.pk)})["workspaces"]}
    assert set(listed) == set(items)
    assert listed[str(off.id)] == {
        "id": str(off.id), "name": "Off", "type": "work", "connectors_allowed": False,
    }


def test_user_workspaces_lists_what_the_list_endpoint_lists(api_client, user, other_user):
    mine = services.create_workspace(user=user, name="Mine", type="work")
    gone = services.create_workspace(user=user, name="Gone", type="work")
    gone.deleted_at = timezone.now()
    gone.save(update_fields=["deleted_at"])
    theirs = services.create_workspace(user=other_user, name="Theirs", type="work")
    WorkspaceMember.objects.create(
        workspace=theirs, user=user, role="member", accepted_at=timezone.now(),
        suspended_at=timezone.now(), suspension_reason="account_deactivated",
    )
    api_client.force_authenticate(user=user)
    via_http = [w["id"] for w in api_client.get(f"{BASE}/").json()["workspaces"]]
    via_function = [w["id"] for w in functions.user_workspaces({"user_id": str(user.pk)})["workspaces"]]
    assert via_function == via_http == [str(mine.id)]
    assert functions.user_workspaces({"user_id": str(uuid.uuid4())}) == {"workspaces": []}


def test_a_malformed_stored_switch_reads_as_off(org):
    org.settings = {"security": {"connectors_allowed": "yes"}}
    org.save(update_fields=["settings"])
    assert services.connectors_allowed_for(org) is False
    org.settings = {"security": {}}
    org.save(update_fields=["settings"])
    assert services.connectors_allowed_for(org) is True


def test_the_functions_are_registered_with_their_schemas():
    from stapel_core.comm.registry import function_registry

    for name in (functions.CHECK_MEMBERSHIPS, functions.CHECK_CAPABILITIES,
                 functions.USER_WORKSPACES):
        assert function_registry._providers.get(name) is not None, name
