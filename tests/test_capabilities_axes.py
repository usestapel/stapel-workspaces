"""Every route axis is reflected in ``GET v1/capabilities``.

The frontend builds its screens from the answer, not from the configuration.
Each key is computed from the same flag tuple the URLconf gates its block
with (``urls_v1.*_FLAGS``), so what the page offers and what the backend
serves are one answer. Every key is present whatever the configuration.
"""
import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from stapel_workspaces import urls_v1
from stapel_workspaces._codegen_settings import FULL_SURFACE
from stapel_workspaces.conf import SURFACE_AXES

from .surface_helpers import shipped_defaults

URL = "/workspaces/api/workspaces/v1/capabilities"
ALL_OFF = {axis: False for axis in FULL_SURFACE}

#: Answer path -> (gate tuple in urls_v1, the axes it must follow).
REPORTED = {
    "invitations.email": ("INVITATIONS_FLAGS", ("WORKSPACES_INVITATIONS",)),
    "invitations.mine": ("MY_INVITATIONS_FLAGS", ("WORKSPACES_MY_INVITATIONS",)),
    "join_codes": ("JOIN_CODES_FLAGS", ("WORKSPACES_JOIN_CODES",)),
    "provisioning": ("PROVISIONING_FLAGS", ("WORKSPACES_PROVISIONING",)),
    "internal_api": ("INTERNAL_API_FLAGS", ("WORKSPACES_INTERNAL_API",)),
    "access_state": ("ACCESS_STATE_FLAGS", (
        "WORKSPACES_PHONE_INVITATIONS",
        "WORKSPACES_MY_INVITATIONS",
        "WORKSPACES_JOIN_CODES",
    )),
}


def _get(config):
    with shipped_defaults(), override_settings(STAPEL_WORKSPACES=config):
        response = APIClient().get(URL)
    assert response.status_code == 200, response.content
    return response.json()


def _at(body, dotted):
    for part in dotted.split("."):
        body = body[part]
    return body


def _shape(body):
    return {
        key: sorted(value) if isinstance(value, dict) else type(value).__name__
        for key, value in body.items()
    }


EXPECTED_SHAPE = {
    "invitations": ["email", "mine", "phone"],
    "join_codes": "bool",
    "access_state": "bool",
    "provisioning": "bool",
    "internal_api": "bool",
    "create_policy": "str",
}


@pytest.mark.django_db
def test_the_answer_is_public_and_has_every_key_with_all_off():
    body = _get(ALL_OFF)
    assert _shape(body) == EXPECTED_SHAPE
    assert body["invitations"] == {"email": False, "phone": False, "mine": False}
    assert [k for k in ("join_codes", "access_state", "provisioning", "internal_api") if body[k]] == []


@pytest.mark.django_db
def test_the_answer_with_all_on():
    body = _get(FULL_SURFACE)
    assert _shape(body) == EXPECTED_SHAPE
    assert body["invitations"] == {"email": True, "phone": True, "mine": True}
    assert all(body[k] for k in ("join_codes", "access_state", "provisioning", "internal_api"))


@pytest.mark.django_db
def test_the_shipped_defaults():
    body = _get({})
    assert body == {
        "invitations": {"email": True, "phone": False, "mine": False},
        "join_codes": False,
        "access_state": False,
        "provisioning": True,
        "internal_api": True,
        "create_policy": "open",
    }


@pytest.mark.django_db
@pytest.mark.parametrize("path", sorted(REPORTED))
@pytest.mark.parametrize("value", [False, True])
def test_each_key_follows_its_axis_alone(path, value):
    _, axes = REPORTED[path]
    for axis in axes:
        body = _get({**ALL_OFF, "WORKSPACES_INVITATIONS": True, axis: value})
        if path == "invitations.email":
            body = _get({**ALL_OFF, axis: value})
        assert _at(body, path) is value, (axis, path)


@pytest.mark.django_db
@pytest.mark.parametrize("invitations", [False, True])
@pytest.mark.parametrize("phone", [False, True])
def test_phone_is_on_only_with_the_invite_route_to_carry_it(invitations, phone):
    body = _get({
        **ALL_OFF,
        "WORKSPACES_INVITATIONS": invitations,
        "WORKSPACES_PHONE_INVITATIONS": phone,
    })
    assert body["invitations"]["phone"] is (invitations and phone)


@pytest.mark.parametrize("path", sorted(REPORTED))
def test_each_key_reads_the_tuple_the_urlconf_gates_with(path):
    tuple_name, axes = REPORTED[path]
    gate = getattr(urls_v1, tuple_name)
    assert gate == axes
    assert gate in {entry.flags for entry in urls_v1.GATE_REGISTRY.values()}


def test_every_route_axis_is_reported():
    reported = {axis for _, axes in REPORTED.values() for axis in axes}
    assert reported | {"WORKSPACES_PHONE_INVITATIONS"} == set(SURFACE_AXES)


@pytest.mark.django_db
@pytest.mark.parametrize("config,policy", [
    ({}, "open"),
    ({"STREET_LANDING_MODE": "none"}, "instance_owner"),
    ({"WORKSPACE_CREATE_POLICY": "closed"}, "closed"),
])
def test_create_policy_is_the_effective_one(config, policy):
    assert _get(config)["create_policy"] == policy


def test_the_view_needs_no_session():
    from rest_framework.permissions import AllowAny

    from stapel_workspaces.views import WorkspacesCapabilitiesView

    assert WorkspacesCapabilitiesView.authentication_classes == []
    assert WorkspacesCapabilitiesView.permission_classes == [AllowAny]
