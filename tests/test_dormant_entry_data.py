"""Rows an entry axis that is now off leaves unused are reported, not lost.

``check_dormant_entry_data`` (W006) is a database check: ``migrate`` and
``check --database`` run it. W005 is the settings-side evidence: a join-code
knob the host set while join codes are off.
"""
import pytest
from django.core import checks as dj_checks
from django.db import ProgrammingError, connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from stapel_workspaces import checks, services
from stapel_workspaces.models import JoinRequest, Role

from .surface_helpers import shipped_defaults
from .test_membership_entry import PHONE, _user

ON = {
    "WORKSPACES_JOIN_CODES": True,
    "WORKSPACES_PHONE_INVITATIONS": True,
    "WORKSPACES_MY_INVITATIONS": True,
}


@pytest.fixture
def org(db, monkeypatch):
    monkeypatch.setattr(
        "stapel_core.notifications.request_notification", lambda *a, **k: True
    )
    owner = _user("owner")
    ws = services.create_workspace(user=owner, name="Pine Hill", type="work")
    return ws, owner


def _w006(config):
    with shipped_defaults(), override_settings(STAPEL_WORKSPACES=config):
        return [
            f for f in checks.check_dormant_entry_data(None, databases=["default"])
            if f.id == "stapel_workspaces.W006"
        ]


def _code_and_request(ws, owner):
    with override_settings(STAPEL_WORKSPACES=ON):
        services.rotate_join_code(workspace=ws, actor=owner)
    JoinRequest.objects.create(workspace=ws, user=_user("requester"), payload={})


def _phone_invitation(ws, owner):
    with override_settings(STAPEL_WORKSPACES=ON):
        services.create_invitation(
            workspace=ws, phone=PHONE, role=Role.MEMBER, invited_by=owner
        )


@pytest.mark.django_db
def test_a_stored_join_code_and_request_with_join_codes_off_are_reported(org):
    ws, owner = org
    _code_and_request(ws, owner)
    found = _w006({})
    assert len(found) == 2
    assert all("WORKSPACES_JOIN_CODES" in f.msg for f in found)
    assert any("has 1 workspace(s) hold a join code" in f.msg for f in found)
    assert any("has 1 pending join request(s)" in f.msg for f in found)


@pytest.mark.django_db
def test_a_live_phone_invitation_with_phone_invitations_off_is_reported(org):
    ws, owner = org
    _phone_invitation(ws, owner)
    found = _w006({})
    assert len(found) == 1
    assert "WORKSPACES_PHONE_INVITATIONS" in found[0].msg
    assert "has 1 live phone invitation(s)" in found[0].msg


@pytest.mark.django_db
def test_an_email_invitation_is_no_evidence(org):
    ws, owner = org
    with override_settings(STAPEL_WORKSPACES=ON):
        services.create_invitation(
            workspace=ws, email="a@example.com", role=Role.MEMBER, invited_by=owner
        )
    assert _w006({}) == []


@pytest.mark.django_db
def test_no_dormant_rows_no_finding(org):
    assert _w006({}) == []


@pytest.mark.django_db
def test_axes_on_cost_no_query(org):
    ws, owner = org
    _code_and_request(ws, owner)
    _phone_invitation(ws, owner)
    with CaptureQueriesContext(connection) as queries:
        found = _w006(ON)
    assert found == []
    assert len(queries) == 0


@pytest.mark.django_db
def test_absent_tables_are_not_a_finding(org, monkeypatch):
    def missing(alias):
        raise ProgrammingError('relation "stapel_workspaces_workspace" does not exist')

    monkeypatch.setattr(checks, "_dormant_rows", missing)
    assert _w006({}) == []


@pytest.mark.django_db
def test_runs_with_the_database_checks_only(org):
    ws, owner = org
    _code_and_request(ws, owner)
    with shipped_defaults(), override_settings(STAPEL_WORKSPACES={}):
        plain = dj_checks.run_checks()
        with_db = dj_checks.run_checks(databases=["default"])
    assert not [f for f in plain if f.id == "stapel_workspaces.W006"]
    assert [f for f in with_db if f.id == "stapel_workspaces.W006"]


@pytest.mark.parametrize("key,value", [
    ("JOIN_CODE_LENGTH", 10),
    ("JOIN_CODE_THROTTLE", "5/min"),
    ("JOIN_REQUEST_DEFAULT_ROLE", "viewer"),
])
@pytest.mark.parametrize("join_codes", [False, True])
def test_a_join_code_knob_set_by_the_host_warns_only_with_join_codes_off(key, value, join_codes):
    with shipped_defaults(), override_settings(
        STAPEL_WORKSPACES={"WORKSPACES_JOIN_CODES": join_codes, key: value}
    ):
        found = [f for f in checks.check_route_axes(None) if f.id == "stapel_workspaces.W005"]
    if join_codes:
        assert found == []
    else:
        assert len(found) == 1 and key in found[0].msg


def test_the_shipped_join_code_defaults_do_not_warn():
    with shipped_defaults(), override_settings(STAPEL_WORKSPACES={}):
        assert not [f for f in checks.check_route_axes(None) if f.id == "stapel_workspaces.W005"]


@pytest.mark.parametrize("key", ["JOIN_CODE_LENGTH", "JOIN_CODE_THROTTLE", "JOIN_REQUEST_DEFAULT_ROLE"])
@pytest.mark.parametrize("raw,warns", [("", False), ("   ", False), ("x", True)])
def test_an_environment_variable_counts_as_set_only_when_not_empty(monkeypatch, key, raw, warns):
    monkeypatch.setenv(key, raw)
    with shipped_defaults(), override_settings(STAPEL_WORKSPACES={}):
        found = [f for f in checks.check_route_axes(None) if f.id == "stapel_workspaces.W005"]
    assert bool(found) is warns
