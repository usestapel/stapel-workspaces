"""The system check on role ranks relative to ``owner`` (W007)."""
from io import StringIO

import pytest
from django.core.checks import Tags
from django.core.management import call_command
from django.core.management.base import SystemCheckError
from django.test import override_settings

from stapel_workspaces.capabilities import role_rank
from stapel_workspaces.checks import check_role_ranks

W007 = "stapel_workspaces.W007"
# The suite's settings carry admin findings of their own; the check is tagged
# ``compatibility``.
TAGS = [Tags.compatibility]


def _role(rank):
    return {"rank": rank, "capabilities": ["workspace.view"]}


def _run(roles):
    with override_settings(STAPEL_WORKSPACES={"ROLES": roles}):
        return check_role_ranks(None)


def test_builtin_roles_only_report_nothing():
    assert check_role_ranks(None) == []
    assert _run({}) == []
    assert _run(None) == []


@pytest.mark.parametrize("rank, reported", [(399, False), (400, True), (401, True)])
def test_product_role_against_the_owner_rank(rank, reported):
    found = _run({"director": _role(rank)})
    assert [w.id for w in found] == ([W007] if reported else [])
    if reported:
        assert found[0].level == 30  # Warning, not Error
        assert "'director'" in found[0].msg
        assert f"rank {rank}" in found[0].msg
        assert "'owner' rank 400" in found[0].msg
        assert "SILENCED_SYSTEM_CHECKS" in found[0].hint


def test_one_warning_per_role():
    found = _run({"director": _role(400), "partner": _role(500), "clerk": _role(150)})
    assert [w.id for w in found] == [W007, W007]
    assert "'director'" in found[0].msg
    assert "'partner'" in found[1].msg


def test_a_builtin_role_replaced_by_the_host_is_read():
    found = _run({"admin": _role(400)})
    assert len(found) == 1
    assert "'admin'" in found[0].msg


@pytest.mark.parametrize("override", [_role(250), _role(1000), {}, None, "x"])
def test_an_owner_override_does_not_move_the_owner_rank(override):
    with override_settings(STAPEL_WORKSPACES={"ROLES": {"owner": override}}):
        assert role_rank("owner") == 400
        assert check_role_ranks(None) == []


@pytest.mark.parametrize("roles", [
    ["director"],
    "director",
    {"director": "x"},
    {"director": None},
    {"director": []},
    {"director": {}},
    {"director": {"capabilities": []}},
    {"director": _role("500")},
    {"director": _role(500.0)},
    {"director": _role(None)},
])
def test_malformed_entries_are_left_to_the_other_checks(roles):
    assert _run(roles) == []


@pytest.mark.django_db
def test_manage_check_passes_with_the_warning():
    with override_settings(STAPEL_WORKSPACES={"ROLES": {"director": _role(400)}}):
        err = StringIO()
        call_command("check", tags=TAGS, stderr=err)  # no exception: exit code 0
        assert W007 in err.getvalue()
        with pytest.raises(SystemCheckError, match="W007"):
            call_command(
                "check", tags=TAGS, fail_level="WARNING", stderr=StringIO(),
            )


@pytest.mark.django_db
def test_the_warning_can_be_silenced():
    with override_settings(
        STAPEL_WORKSPACES={"ROLES": {"director": _role(400)}},
        SILENCED_SYSTEM_CHECKS=[W007],
    ):
        err = StringIO()
        call_command("check", tags=TAGS, stderr=err)
        assert W007 not in err.getvalue()
