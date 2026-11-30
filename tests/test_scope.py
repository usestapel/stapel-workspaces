"""``scope``: the request's workspace and the questions other modules' providers ask."""
import uuid
from types import SimpleNamespace

import pytest
from django.utils import timezone

from stapel_workspaces.models import Role, Workspace, WorkspaceMember
from stapel_workspaces.scope import WorkspaceScope, active_workspace_id, grants, is_member
from stapel_workspaces.services import create_workspace

pytestmark = pytest.mark.django_db


def _request(user, header=None):
    meta = {"HTTP_X_WORKSPACE_ID": header} if header is not None else {}
    return SimpleNamespace(user=user, META=meta)


def _join(ws, user, role=Role.MEMBER, **extra):
    return WorkspaceMember.objects.create(
        workspace=ws, user=user, role=role, accepted_at=timezone.now(), **extra)


def test_the_only_workspace_is_the_active_one(user):
    ws = create_workspace(user=user, name="Village")
    assert active_workspace_id(_request(user)) == str(ws.pk)


def test_header_picks_among_several(user, other_user):
    a = create_workspace(user=user, name="A")
    b = create_workspace(user=other_user, name="B")
    _join(b, user)
    assert active_workspace_id(_request(user)) == ""  # two, nothing chosen
    assert active_workspace_id(_request(user, str(b.pk))) == str(b.pk)
    assert active_workspace_id(_request(user, str(a.pk))) == str(a.pk)


def test_header_for_a_foreign_workspace_is_no_scope(user, other_user):
    create_workspace(user=user, name="Mine")
    theirs = create_workspace(user=other_user, name="Theirs")
    assert active_workspace_id(_request(user, str(theirs.pk))) == ""
    assert active_workspace_id(_request(user, "not-a-uuid")) == ""


def test_preferred_then_default(user, other_user, settings):
    a = create_workspace(user=user, name="A")
    b = create_workspace(user=other_user, name="B")
    _join(b, user)
    settings.STAPEL_WORKSPACES = {**getattr(settings, "STAPEL_WORKSPACES", {}),
                                  "DEFAULT_WORKSPACE_ID": str(b.pk)}
    assert active_workspace_id(_request(user)) == str(b.pk)
    WorkspaceMember.objects.filter(workspace=a, user=user).update(is_preferred=True)
    assert active_workspace_id(_request(user)) == str(a.pk)


def test_suspended_or_deleted_membership_is_no_scope(user, other_user):
    ws = create_workspace(user=other_user, name="W")
    m = _join(ws, user)
    assert is_member(user, ws.pk)
    m.suspended_at = timezone.now()
    m.save(update_fields=["suspended_at"])
    assert not is_member(user, ws.pk)
    assert active_workspace_id(_request(user, str(ws.pk))) == ""
    Workspace.objects.filter(pk=ws.pk).update(deleted_at=timezone.now())
    assert not is_member(other_user, ws.pk)


def test_anonymous_and_empty_keys(user):
    anon = SimpleNamespace(is_authenticated=False, pk=None)
    assert active_workspace_id(_request(anon)) == ""
    assert not is_member(user, "") and not is_member(user, uuid.uuid4())
    assert not grants(user, "", "members.invite")


def test_grants_follow_the_role(user, other_user):
    ws = create_workspace(user=user, name="W")
    _join(ws, other_user, role=Role.MEMBER)
    assert grants(user, ws.pk, "members.invite")
    assert not grants(other_user, ws.pk, "members.invite")


def test_answer_is_remembered_per_request(user, django_assert_num_queries):
    create_workspace(user=user, name="W")
    request = _request(user)
    active_workspace_id(request)
    with django_assert_num_queries(0):
        active_workspace_id(request)


def test_mixin_narrows_a_queryset(user, other_user):
    mine = create_workspace(user=user, name="Mine")
    create_workspace(user=other_user, name="Theirs")
    scope = WorkspaceScope()
    qs = scope.only_workspace(Workspace.objects.all(), _request(user), field="pk")
    assert list(qs) == [mine]
    lost = SimpleNamespace(is_authenticated=True, is_anonymous=False, pk=uuid.uuid4())
    assert list(scope.only_workspace(Workspace.objects.all(), _request(lost), field="pk")) == []
