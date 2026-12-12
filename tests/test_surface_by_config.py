"""A surface the configuration did not open is not mounted.

The ``WORKSPACES_*`` route axes decide what ``include("stapel_workspaces.urls")``
mounts: an axis that is off leaves its routes unresolvable (404) and its
operations out of the OpenAPI schema the deployment generates at runtime.

Each test rebuilds the URLconf under a configuration against the shipped
defaults (``surface_helpers.surface``); the suite's own mount runs with every
surface on.
"""
import pytest

from stapel_workspaces import urls_v1
from stapel_workspaces._codegen_settings import FULL_SURFACE

from .surface_helpers import surface

#: The module-relative routes of 0.38.1, verbatim from
#: ``git show v0.38.1:urls_v1.py``: the surface the shipped defaults mount,
#: plus capabilities.
SURFACE_0_38_1 = [
    "",
    "roles",
    "instance",
    "me/preferred-workspace",
    "<uuid:workspace_id>",
    "<uuid:workspace_id>/members",
    "<uuid:workspace_id>/audit",
    "<uuid:workspace_id>/members/invite",
    "<uuid:workspace_id>/members/provision",
    "<uuid:workspace_id>/members/<uuid:user_id>",
    "<uuid:workspace_id>/members/<uuid:user_id>/name",
    "<uuid:workspace_id>/members/<uuid:user_id>/password/reset",
    "<uuid:workspace_id>/invitations",
    "<uuid:workspace_id>/invitations/<uuid:invitation_id>/revoke",
    "<uuid:workspace_id>/invitations/<uuid:invitation_id>/name",
    "<uuid:workspace_id>/invitations/<uuid:invitation_id>/resend",
    "invitations/accept",
    "invitations/<str:token>",
    "invitations/<str:token>/decline",
    "invitations/<str:token>/claim",
    "internal/<uuid:workspace_id>/members/<uuid:user_id>",
    "internal/users/<uuid:user_id>/personal",
    "error-keys/",
]

#: Axis -> the routes it alone gates.
BLOCKS = {
    "WORKSPACES_INVITATIONS": [
        "<uuid:workspace_id>/members/invite",
        "<uuid:workspace_id>/invitations",
        "<uuid:workspace_id>/invitations/<uuid:invitation_id>/revoke",
        "<uuid:workspace_id>/invitations/<uuid:invitation_id>/name",
        "<uuid:workspace_id>/invitations/<uuid:invitation_id>/resend",
        "invitations/accept",
        "invitations/<str:token>",
        "invitations/<str:token>/decline",
        "invitations/<str:token>/claim",
    ],
    "WORKSPACES_MY_INVITATIONS": [
        "me/invitations",
        "me/invitations/<uuid:invitation_id>/accept",
    ],
    "WORKSPACES_JOIN_CODES": [
        "me/join-requests",
        "me/join-requests/<uuid:join_request_id>",
        "me/join-requests/<uuid:join_request_id>/cancel",
        "join-codes/<str:code>",
        "join-requests",
        "<uuid:workspace_id>/join-code",
        "<uuid:workspace_id>/join-code/rotate",
        "<uuid:workspace_id>/join-requests",
        "<uuid:workspace_id>/join-requests/<uuid:join_request_id>/approve",
        "<uuid:workspace_id>/join-requests/<uuid:join_request_id>/decline",
    ],
    "WORKSPACES_PROVISIONING": [
        "<uuid:workspace_id>/members/provision",
        "<uuid:workspace_id>/members/<uuid:user_id>/password/reset",
    ],
    "WORKSPACES_INTERNAL_API": [
        "internal/<uuid:workspace_id>/members/<uuid:user_id>",
        "internal/users/<uuid:user_id>/personal",
    ],
}
ACCESS = "me/access"
#: The flags that mount ``me/access`` (any one of them).
ACCESS_FLAGS = (
    "WORKSPACES_PHONE_INVITATIONS",
    "WORKSPACES_MY_INVITATIONS",
    "WORKSPACES_JOIN_CODES",
)
ALWAYS_ON = [
    "",
    "roles",
    "instance",
    "capabilities",
    "me/preferred-workspace",
    "<uuid:workspace_id>",
    "<uuid:workspace_id>/members",
    "<uuid:workspace_id>/members/<uuid:user_id>",
    "<uuid:workspace_id>/members/<uuid:user_id>/name",
    "<uuid:workspace_id>/audit",
    "error-keys/",
]
#: Routes in the published schema (error-keys/ is excluded from it).
NOT_IN_SCHEMA = {"error-keys/"}
INVITE = "<uuid:workspace_id>/members/invite"
ALL_OFF = {axis: False for axis in FULL_SURFACE}


def _gated_elsewhere(axis):
    return [r for other, routes in BLOCKS.items() if other != axis for r in routes]


def test_the_default_configuration_is_the_0_38_1_surface_plus_capabilities():
    with surface({}) as s:
        assert sorted(s.routes) == sorted(SURFACE_0_38_1 + ["capabilities"])
        assert len(s.routes) == len(set(s.routes))
        assert [r for r in s.routes if not s.resolves(r)] == []


@pytest.mark.parametrize("axis", sorted(BLOCKS))
def test_an_axis_off_unmounts_its_routes_and_their_operations(axis):
    with surface({**FULL_SURFACE, axis: False}) as s:
        assert [r for r in BLOCKS[axis] if s.resolves(r)] == []
        assert [r for r in BLOCKS[axis] if s.in_schema(r)] == []
        # Everything else is still there.
        rest = _gated_elsewhere(axis) + ALWAYS_ON
        assert [r for r in rest if not s.resolves(r)] == []
        assert [r for r in rest if r not in NOT_IN_SCHEMA and not s.in_schema(r)] == []


@pytest.mark.parametrize("axis", sorted(BLOCKS))
def test_an_axis_on_mounts_its_routes_and_their_operations(axis):
    with surface({**FULL_SURFACE, axis: True}) as s:
        assert [r for r in BLOCKS[axis] if not s.resolves(r)] == []
        assert [r for r in BLOCKS[axis] if not s.in_schema(r)] == []


@pytest.mark.parametrize("axis", sorted(BLOCKS))
def test_one_flag_opens_exactly_its_own_block(axis):
    with surface({**ALL_OFF, axis: True}) as s:
        assert [r for r in BLOCKS[axis] if not s.resolves(r)] == []
        assert [r for r in _gated_elsewhere(axis) if s.resolves(r)] == []
        assert [r for r in _gated_elsewhere(axis) if s.in_schema(r)] == []
        assert s.resolves(ACCESS) is (axis in ACCESS_FLAGS)
        assert [r for r in ALWAYS_ON if not s.resolves(r)] == []


def test_all_axes_off_leaves_only_the_always_on_routes():
    with surface(ALL_OFF) as s:
        assert sorted(s.routes) == sorted(ALWAYS_ON)


@pytest.mark.parametrize("flag", ACCESS_FLAGS)
def test_any_one_entry_feature_mounts_access_state(flag):
    with surface({**ALL_OFF, "WORKSPACES_INVITATIONS": True, flag: True}) as s:
        assert s.resolves(ACCESS)
        assert s.in_schema(ACCESS)


def test_no_entry_feature_no_access_state():
    with surface({**FULL_SURFACE, **{f: False for f in ACCESS_FLAGS}}) as s:
        assert not s.resolves(ACCESS)
        assert not s.in_schema(ACCESS)


def test_phone_invitations_off_drops_the_phones_field_from_the_invite_schema():
    with surface({**FULL_SURFACE, "WORKSPACES_PHONE_INVITATIONS": False}) as s:
        fields = s.request_properties(INVITE)
        required = s.request_required(INVITE)
        emails = s.schema["components"]["schemas"]["MemberInviteRequest"]["properties"]["emails"]
    assert emails["description"] == "One or more emails to invite"
    assert emails["example"] == ["alice@example.com"]
    assert "phones" not in fields
    # The host payload is not a phone feature: email invitations carry it too.
    assert {"emails", "payload", "role"} <= fields
    # Emails are the only anchor left, so the schema requires them.
    assert "emails" in required


def test_phone_invitations_on_requires_neither_list():
    with surface({**FULL_SURFACE, "WORKSPACES_PHONE_INVITATIONS": True}) as s:
        required = s.request_required(INVITE)
    assert not {"emails", "phones"} & required


def test_phone_invitations_on_carries_the_phones_field():
    with surface({**FULL_SURFACE, "WORKSPACES_PHONE_INVITATIONS": True}) as s:
        assert "phones" in s.request_properties(INVITE)


def test_capabilities_does_not_collide_with_a_workspace_id():
    from django.urls import resolve

    with surface({}) as s:
        match = resolve("/workspaces/api/v1/capabilities", urlconf=s.urlconf)
        assert match.url_name == "workspace-capabilities"
        assert s.in_schema("capabilities")


def test_the_registry_describes_the_full_surface_whatever_is_mounted():
    with surface(ALL_OFF):
        names = set(urls_v1.GATE_REGISTRY)
        flags = {name: entry.flags for name, entry in urls_v1.GATE_REGISTRY.items()}
    assert {
        "workspaces", "members", "audit", "capabilities", "error_keys",
        "invitations", "my_invitations", "join_codes", "access",
        "provisioning", "internal_api",
    } == names
    assert flags["access"] == urls_v1.ACCESS_STATE_FLAGS == ACCESS_FLAGS
    assert flags["invitations"] == urls_v1.INVITATIONS_FLAGS
    assert flags["my_invitations"] == urls_v1.MY_INVITATIONS_FLAGS
    assert flags["join_codes"] == urls_v1.JOIN_CODES_FLAGS
    assert flags["provisioning"] == urls_v1.PROVISIONING_FLAGS
    assert flags["internal_api"] == urls_v1.INTERNAL_API_FLAGS
    for always in ("workspaces", "members", "audit", "capabilities", "error_keys"):
        assert flags[always] == ()


def test_every_always_on_block_says_why():
    from stapel_core.django.surface import SURFACE_REGISTRY

    with surface({}):
        blocks = {
            name: block for name, block in SURFACE_REGISTRY.items()
            if name.startswith("workspaces.")
        }
    assert set(blocks) == {f"workspaces.{n}" for n in urls_v1.GATE_REGISTRY}
    assert [n for n, b in blocks.items() if not b.flags and not b.reason] == []


def test_a_factory_can_force_a_block_and_core_sees_it():
    """``enabled=True`` mounts a block against its flags; core's boot check
    reports it (W001), so forcing a door open is not a quiet choice."""
    from stapel_core.django import surface as core_surface

    with surface({}):
        forced = urls_v1.get_join_codes_urls(enabled=True)
        found = core_surface.check_surface()
    assert forced
    assert core_surface.W001_BLOCK_MOUNTED_OFF in [f.id for f in found]
