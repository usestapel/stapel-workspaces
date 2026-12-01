"""Membership entry (0.41) — the review findings, pinned by outcome.

* An invitation found WITHOUT its token (``me/invitations``, accept by id,
  ``me/access``) is addressed by an address the account PROVED: a verified
  phone, or a verified email. Typing somebody's address into an account
  proves nothing; the token path keeps its own proof (the link itself).
* ``last_sent_at`` is stamped only when the notifications seam took the
  request; a refused hand-off does not read as "sent".
* A removal trace does not outlive the account's own later departure.
"""

import pytest

from stapel_workspaces import services
from stapel_workspaces.models import (
    Role,
    WorkspaceMember,
    WorkspaceMemberRemoval,
)

from .test_membership_entry import BASE, _access, _approve, _client, _submit, _user


@pytest.fixture(autouse=True)
def _no_throttles(settings):
    settings.STAPEL_WORKSPACES = {"INVITATION_THROTTLE": None, "JOIN_CODE_THROTTLE": None}


@pytest.fixture
def org(db):
    owner = _user("owner")
    ws = services.create_workspace(user=owner, name="Pine Hill", type="work")
    return ws, owner


@pytest.fixture
def coded(org):
    ws, owner = org
    code = services.rotate_join_code(workspace=ws, actor=owner)
    return ws, owner, code


def _email_invite(ws, owner, email="invitee@example.com"):
    return services.create_invitation(
        workspace=ws, email=email, role=Role.ADMIN, invited_by=owner,
    )


def _unverified(name, email):
    user = _user(name, email=email)
    user.is_email_verified = False
    user.save(update_fields=["is_email_verified"])
    return user


def _verified(name, email):
    user = _user(name, email=email)
    user.is_email_verified = True
    user.save(update_fields=["is_email_verified"])
    return user


@pytest.mark.django_db
class TestEmailAnchorWithoutToken:
    def test_an_unverified_email_does_not_see_the_invitation(self, org):
        ws, owner = org
        _email_invite(ws, owner)
        squatter = _unverified("squatter", "invitee@example.com")
        assert _client(squatter).get(f"{BASE}/me/invitations").json() == []
        assert _access(squatter)["workspaces"] == []

    def test_an_unverified_email_cannot_accept_by_id(self, org):
        ws, owner = org
        inv = _email_invite(ws, owner)
        squatter = _unverified("squatter", "invitee@example.com")
        resp = _client(squatter).post(f"{BASE}/me/invitations/{inv.pk}/accept")
        assert resp.status_code == 404
        assert not WorkspaceMember.objects.filter(workspace=ws, user=squatter).exists()

    def test_a_verified_email_sees_and_accepts_by_id(self, org):
        ws, owner = org
        inv = _email_invite(ws, owner)
        invitee = _verified("invitee", "Invitee@Example.com")
        client = _client(invitee)
        assert [i["id"] for i in client.get(f"{BASE}/me/invitations").json()] == [str(inv.pk)]
        assert _access(invitee)["workspaces"][0]["state"] == "invited"
        resp = client.post(f"{BASE}/me/invitations/{inv.pk}/accept")
        assert resp.status_code == 200, resp.content

    def test_the_token_path_keeps_the_link_as_its_proof(self, org):
        ws, owner = org
        inv = _email_invite(ws, owner)
        holder = _unverified("holder", "invitee@example.com")
        resp = _client(holder).post(
            f"{BASE}/invitations/accept", {"token": inv.token}, format="json"
        )
        assert resp.status_code == 200, resp.content


@pytest.mark.django_db
class TestSentStampIsTheSeamsAnswer:
    @pytest.mark.parametrize("anchor", ["email", "phone"])
    def test_a_refused_hand_off_leaves_last_sent_at_empty(self, org, monkeypatch, anchor):
        ws, owner = org
        monkeypatch.setattr(
            "stapel_core.notifications.request_notification",
            lambda notification_type, **kwargs: False,
        )
        address = {"email": "x@example.com"} if anchor == "email" else {"phone": "+79991234567"}
        inv = services.create_invitation(
            workspace=ws, role=Role.MEMBER, invited_by=owner, **address
        )
        inv.refresh_from_db()
        assert inv.last_sent_at is None

    def test_an_accepted_hand_off_stamps_it(self, org, monkeypatch):
        ws, owner = org
        monkeypatch.setattr(
            "stapel_core.notifications.request_notification",
            lambda notification_type, **kwargs: True,
        )
        inv = services.create_invitation(
            workspace=ws, phone="+79991234567", role=Role.MEMBER, invited_by=owner
        )
        inv.refresh_from_db()
        assert inv.last_sent_at is not None


@pytest.mark.django_db
def test_leaving_after_a_rejoin_clears_the_old_removal_trace(coded):
    ws, owner, code = coded
    admin = _user("admin")
    WorkspaceMember.objects.create(
        workspace=ws, user=admin, role=Role.ADMIN, accepted_at=ws.created_at
    )
    services.remove_member(
        member=WorkspaceMember.objects.get(workspace=ws, user=admin), actor=owner
    )
    jr_id = _submit(_client(admin), code).json()["id"]
    assert _approve(_client(owner), ws, jr_id, role="admin").status_code == 200
    services.remove_member(
        member=WorkspaceMember.objects.get(workspace=ws, user=admin), actor=admin
    )
    assert not WorkspaceMemberRemoval.objects.filter(workspace=ws, user=admin).exists()
    assert _access(admin)["workspaces"] == []

