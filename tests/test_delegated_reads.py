"""Reads under a delegated token write nothing.

A stapel-core delegated token speaks for a user read-only. The two GETs of
this module that have a side effect — the list's ``ENSURE_LANDING_ON_LIST``
landing and the detail's ``last_accessed_at`` stamp — skip it when
``stapel_core.django.jwt.delegation.is_read_only(request)`` is true. The
token decides; there is no request parameter for it.

The token is minted by core and admitted by core's real authentication
class (``JWTCookieAuthentication``), so the request reaches the view the way
it would in a service that opted in to delegation.
"""
import pytest
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from stapel_workspaces import views
from stapel_workspaces.models import Role, Workspace, WorkspaceMember
from stapel_workspaces.services import create_workspace

BASE = "/workspaces/api/workspaces/v1"
SCOPE = "workspaces.read"
DELEGATION = {
    "ACCEPT": True,
    "SCOPES": {
        SCOPE: {"paths": [rf"{BASE}/", rf"{BASE}/[0-9a-f-]{{36}}"]},
    },
}
WRITES = ("INSERT", "UPDATE", "DELETE")


@pytest.fixture(autouse=True)
def provider():
    from stapel_core.django.jwt.provider import jwt_provider

    jwt_provider.reset()
    yield jwt_provider
    jwt_provider.reset()


@pytest.fixture(autouse=True)
def jwt_authentication(monkeypatch):
    """Mount core's JWT authentication on the two views under test.

    The suite's settings keep DRF's default authentication; a service built
    on core authenticates with this class, which is the one place a
    delegated token is admitted.
    """
    from stapel_core.django.jwt.authentication import JWTCookieAuthentication

    for view in (views.WorkspaceListCreateView, views.WorkspaceDetailView):
        monkeypatch.setattr(view, "authentication_classes", [JWTCookieAuthentication])


def _bearer(provider, user):
    token = provider.create_delegated_token(
        user, scope=SCOPE, actor="client-1", session_id="sess-1"
    )
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _writes(ctx):
    return [
        q["sql"] for q in ctx.captured_queries
        if q["sql"].lstrip().upper().startswith(WRITES)
    ]


@pytest.fixture(autouse=True)
def delegation_on():
    with override_settings(
        STAPEL_DELEGATION=DELEGATION,
        STAPEL_WORKSPACES={"ENSURE_LANDING_ON_LIST": True},
    ):
        yield


@pytest.mark.django_db
class TestDelegatedReadsWriteNothing:
    def test_list_does_not_land_for_delegated(self, api_client, provider, user):
        assert not WorkspaceMember.objects.filter(user=user).exists()
        headers = _bearer(provider, user)
        with CaptureQueriesContext(connection) as ctx:
            resp = api_client.get(f"{BASE}/", **headers)
        assert resp.status_code == 200, resp.content
        assert resp.json()["workspaces"] == []
        assert _writes(ctx) == []
        assert not Workspace.objects.filter(owner=user).exists()

    def test_same_principal_with_its_own_credential_still_lands(
        self, authed_client, user
    ):
        resp = authed_client.get(f"{BASE}/")
        assert resp.status_code == 200, resp.content
        assert len(resp.json()["workspaces"]) == 1
        assert Workspace.objects.filter(owner=user).count() == 1

    def test_detail_does_not_stamp_recency_for_delegated(
        self, api_client, provider, user, other_user
    ):
        org = create_workspace(user=other_user, name="Acme")
        WorkspaceMember.objects.create(
            workspace=org, user=user, role=Role.MEMBER, accepted_at=timezone.now()
        )
        headers = _bearer(provider, user)
        with CaptureQueriesContext(connection) as ctx:
            resp = api_client.get(f"{BASE}/{org.id}", **headers)
        assert resp.status_code == 200, resp.content
        assert resp.json()["id"] == str(org.id)
        assert _writes(ctx) == []
        member = WorkspaceMember.objects.get(workspace=org, user=user)
        assert member.last_accessed_at is None

    def test_detail_stamps_recency_for_the_user_itself(
        self, authed_client, user, other_user
    ):
        org = create_workspace(user=other_user, name="Acme")
        WorkspaceMember.objects.create(
            workspace=org, user=user, role=Role.MEMBER, accepted_at=timezone.now()
        )
        resp = authed_client.get(f"{BASE}/{org.id}")
        assert resp.status_code == 200, resp.content
        member = WorkspaceMember.objects.get(workspace=org, user=user)
        assert member.last_accessed_at is not None
