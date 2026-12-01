"""Membership entry (0.41): phone invitations, join codes, join requests,
access state, and the host seams that run inside their transactions.

What is pinned here, by the outcome a client or a host observes:

* a phone invitation is stored in E.164, delivered as an SMS through the
  notifications seam, and accepted only by an account whose VERIFIED phone
  is that number — by token or by id;
* ``INVITATION_ACCEPT_HOOK`` / ``JOIN_REQUEST_APPROVE_HOOK`` run inside the
  membership transaction: a failing or refusing hook leaves no member and
  no decision behind;
* "one live invitation per phone" and "one pending join request per
  (workspace, user)" are database invariants, and the submit path answers
  a lost insert race from the winner's row;
* an approval re-reads the request under the lock, so a second approval
  (or one racing a withdrawal) creates nothing.

SQLite ignores ``SELECT ... FOR UPDATE``; races are reproduced by
committing the competing transition inside the window the code decides in
(the same shape as ``test_membership_invariants.py``).
"""

import json
from pathlib import Path

import jsonschema
import pytest
from django.db import IntegrityError, transaction
from django.test import override_settings

import stapel_workspaces
from stapel_core.comm import subscribe_action
from stapel_workspaces import services
from stapel_workspaces.errors import (
    ERR_400_ALREADY_MEMBER,
    ERR_400_INVALID_INVITATION_PHONE,
    ERR_400_PAYLOAD_TOO_LARGE,
    ERR_403_MISSING_CAPABILITY,
    ERR_404_INVITATION_NOT_FOUND,
    ERR_404_JOIN_CODE_NOT_FOUND,
    ERR_404_JOIN_REQUEST_NOT_FOUND,
    ERR_409_INVITATION_REQUIRES_PHONE_SIGN_IN,
    ERR_409_JOIN_REQUEST_NOT_PENDING,
    ERR_409_JOIN_REQUEST_PENDING,
)
from stapel_workspaces.hooks import HookRefused
from stapel_workspaces.models import (
    JoinRequest,
    JoinRequestStatus,
    Role,
    WorkspaceInvitation,
    WorkspaceMember,
)

BASE = "/workspaces/api/workspaces/v1"
PHONE = "+79991234567"
OTHER_PHONE = "+79997654321"
SCHEMAS = Path(stapel_workspaces.__file__).resolve().parent / "schemas" / "emits"

#: Calls recorded by the module-level hooks below (the settings seam takes a
#: dotted path, so the hooks live at module level).
HOOK_CALLS = []
HOOK_MODE = {"accept": "ok", "approve": "ok", "validator": "ok"}


def accept_hook(*, invitation, member, user, created):
    HOOK_CALLS.append(("accept", dict(invitation.payload), member.pk, user.pk, created))
    if HOOK_MODE["accept"] == "boom":
        raise RuntimeError("host write failed")
    if HOOK_MODE["accept"] == "refuse":
        raise HookRefused("error.409.unit_taken", status=409, params={"unit": "14"})


def approve_hook(*, join_request, member, actor, created):
    HOOK_CALLS.append(("approve", dict(join_request.payload), member.pk, actor.pk, created))
    if HOOK_MODE["approve"] == "boom":
        raise RuntimeError("host write failed")
    if HOOK_MODE["approve"] == "refuse":
        raise HookRefused("error.409.unit_taken", status=409)


def validator(*, workspace, user, payload):
    HOOK_CALLS.append(("validate", dict(payload)))
    if HOOK_MODE["validator"] == "refuse":
        raise HookRefused("error.400.unit_unknown", params={"unit": payload.get("unit")})
    return {"unit": str(payload.get("unit", "")).strip(), "checked": True}


HOOKS = {
    "INVITATION_ACCEPT_HOOK": f"{__name__}.accept_hook",
    "JOIN_REQUEST_APPROVE_HOOK": f"{__name__}.approve_hook",
    "JOIN_REQUEST_VALIDATOR": f"{__name__}.validator",
    "INVITATION_THROTTLE": None,
    "JOIN_CODE_THROTTLE": None,
}


@pytest.fixture(autouse=True)
def hooks(settings):
    HOOK_CALLS.clear()
    HOOK_MODE.update(accept="ok", approve="ok", validator="ok")
    settings.STAPEL_WORKSPACES = dict(HOOKS)
    yield


@pytest.fixture
def letters(monkeypatch):
    sent = []
    monkeypatch.setattr(
        "stapel_core.notifications.request_notification",
        lambda notification_type, **kwargs: sent.append((notification_type, kwargs)),
    )
    return sent


@pytest.fixture
def capture():
    def _capture(name):
        events = []
        subscribe_action(name, events.append)
        return events

    return _capture


def _valid(payload, event):
    schema = json.loads((SCHEMAS / f"{event}.json").read_text())
    jsonschema.validate(payload, schema, format_checker=jsonschema.FormatChecker())


def _user(name, *, phone=None, verified=True, email=None):
    from stapel_core.django.users.models import User

    return User.objects.create_user(
        username=name,
        email=email if email is not None else f"{name}@example.com",
        password="testpass-1234",
        phone=phone,
        is_phone_verified=bool(phone) and verified,
    )


@pytest.fixture
def org(db):
    owner = _user("owner")
    ws = services.create_workspace(user=owner, name="Pine Hill", type="work")
    return ws, owner


def _client(user):
    from rest_framework.test import APIClient

    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _phone_invite(ws, owner, phone=PHONE, payload=None):
    return services.create_invitation(
        workspace=ws, phone=phone, role=Role.MEMBER, invited_by=owner,
        payload=payload or {"unit": "14"},
    )


# ---------------------------------------------------------------------------
# Phone invitations
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestPhoneInvitation:
    def test_invite_by_phone_stores_e164_payload_and_texts_the_link(self, org, letters):
        ws, owner = org
        resp = _client(owner).post(
            f"{BASE}/{ws.id}/members/invite",
            {"phones": ["+7 (999) 123-45-67"], "payload": {"unit": "14"}},
            format="json",
        )
        assert resp.status_code == 201, resp.content
        row = resp.json()["invitations"][0]
        assert (row["anchor"], row["phone"], row["email"]) == ("phone", PHONE, "")
        assert row["payload"] == {"unit": "14"}
        inv = WorkspaceInvitation.objects.get(pk=row["id"])
        assert (inv.phone, inv.email, inv.payload) == (PHONE, "", {"unit": "14"})
        assert [t for t, _ in letters] == [services.NOTIFICATION_INVITATION_PHONE]
        _, kwargs = letters[0]
        assert kwargs["phone"] == PHONE and "email" not in kwargs
        assert kwargs["variables"]["accept_url"].endswith(f"/invite/{inv.token}")
        assert inv.last_sent_at is not None

    def test_emails_and_phones_in_one_request(self, org, letters):
        ws, owner = org
        resp = _client(owner).post(
            f"{BASE}/{ws.id}/members/invite",
            {"emails": ["a@example.com"], "phones": [PHONE]},
            format="json",
        )
        assert resp.status_code == 201
        assert sorted(i["anchor"] for i in resp.json()["invitations"]) == ["email", "phone"]

    def test_an_invalid_phone_is_refused_with_its_key(self, org):
        ws, owner = org
        resp = _client(owner).post(
            f"{BASE}/{ws.id}/members/invite", {"phones": ["12345"]}, format="json"
        )
        assert resp.status_code == 400
        assert ERR_400_INVALID_INVITATION_PHONE in resp.content.decode()

    def test_no_address_at_all_is_refused(self, org):
        ws, owner = org
        resp = _client(owner).post(f"{BASE}/{ws.id}/members/invite", {}, format="json")
        assert resp.status_code == 400

    def test_an_oversized_payload_is_refused(self, org):
        ws, owner = org
        with override_settings(STAPEL_WORKSPACES={**HOOKS, "PAYLOAD_MAX_BYTES": 32}):
            resp = _client(owner).post(
                f"{BASE}/{ws.id}/members/invite",
                {"phones": [PHONE], "payload": {"note": "x" * 64}},
                format="json",
            )
        assert resp.status_code == 400
        assert ERR_400_PAYLOAD_TOO_LARGE in resp.content.decode()
        assert not WorkspaceInvitation.objects.filter(phone=PHONE).exists()

    def test_one_live_invitation_per_phone_is_a_database_rule(self, org):
        ws, owner = org
        first = _phone_invite(ws, owner)
        again = _phone_invite(ws, owner, payload={"unit": "15"})
        assert again.pk == first.pk and again.payload == {"unit": "15"}
        with pytest.raises(IntegrityError), transaction.atomic():
            WorkspaceInvitation.objects.create(
                workspace=ws, phone=PHONE, token="t-dup", expires_at=first.expires_at
            )

    def test_exactly_one_anchor_is_a_database_rule(self, org):
        ws, _ = org
        from django.utils import timezone

        for email, phone in (("x@example.com", PHONE), ("", "")):
            with pytest.raises(IntegrityError), transaction.atomic():
                WorkspaceInvitation.objects.create(
                    workspace=ws, email=email, phone=phone,
                    token=f"t-{email}-{phone}", expires_at=timezone.now(),
                )

    def test_preview_masks_the_phone_and_names_the_anchor(self, org, api_client):
        ws, owner = org
        inv = _phone_invite(ws, owner)
        body = api_client.get(f"{BASE}/invitations/{inv.token}").json()
        assert body["anchor"] == "phone"
        assert body["phone_masked"] == "+7********67"
        assert PHONE not in json.dumps(body)
        assert body["email_masked"] == "" and body["email_registered"] is False
        assert body["payload"] == {"unit": "14"}

    def test_claim_is_not_the_way_in_for_a_phone_invitation(self, org, api_client):
        ws, owner = org
        inv = _phone_invite(ws, owner)
        resp = api_client.post(f"{BASE}/invitations/{inv.token}/claim")
        assert resp.status_code == 409
        assert ERR_409_INVITATION_REQUIRES_PHONE_SIGN_IN in resp.content.decode()

    def test_the_verified_owner_of_the_number_accepts_and_the_hook_sees_the_payload(self, org):
        ws, owner = org
        inv = _phone_invite(ws, owner)
        invitee = _user("invitee", phone=PHONE)
        resp = _client(invitee).post(
            f"{BASE}/invitations/accept", {"token": inv.token}, format="json"
        )
        assert resp.status_code == 200, resp.content
        member = WorkspaceMember.objects.get(workspace=ws, user=invitee)
        assert member.accepted_at is not None
        assert HOOK_CALLS == [("accept", {"unit": "14"}, member.pk, invitee.pk, True)]

    @pytest.mark.parametrize(
        "phone,verified", [(PHONE, False), (OTHER_PHONE, True), (None, False)]
    )
    def test_nobody_else_can_accept_it(self, org, phone, verified):
        ws, owner = org
        inv = _phone_invite(ws, owner)
        stranger = _user("stranger", phone=phone, verified=verified)
        resp = _client(stranger).post(
            f"{BASE}/invitations/accept", {"token": inv.token}, format="json"
        )
        assert resp.status_code == 404
        assert ERR_404_INVITATION_NOT_FOUND in resp.content.decode()
        assert not WorkspaceMember.objects.filter(workspace=ws, user=stranger).exists()

    def test_a_failing_accept_hook_rolls_the_membership_back(self, org):
        ws, owner = org
        inv = _phone_invite(ws, owner)
        invitee = _user("invitee", phone=PHONE)
        HOOK_MODE["accept"] = "boom"
        with pytest.raises(RuntimeError):
            services.accept_invitation(invitation=inv, user=invitee)
        assert not WorkspaceMember.objects.filter(workspace=ws, user=invitee).exists()
        inv.refresh_from_db()
        assert inv.accepted_at is None

    def test_a_refusing_accept_hook_answers_the_host_key_and_rolls_back(self, org):
        ws, owner = org
        inv = _phone_invite(ws, owner)
        invitee = _user("invitee", phone=PHONE)
        HOOK_MODE["accept"] = "refuse"
        resp = _client(invitee).post(
            f"{BASE}/invitations/accept", {"token": inv.token}, format="json"
        )
        assert resp.status_code == 409
        assert "error.409.unit_taken" in resp.content.decode()
        assert not WorkspaceMember.objects.filter(workspace=ws, user=invitee).exists()
        inv.refresh_from_db()
        assert inv.accepted_at is None

    def test_my_invitations_and_accept_by_id(self, org):
        ws, owner = org
        inv = _phone_invite(ws, owner)
        invitee = _user("invitee", phone=PHONE)
        client = _client(invitee)
        mine = client.get(f"{BASE}/me/invitations").json()
        assert [i["id"] for i in mine] == [str(inv.pk)]
        assert mine[0]["payload"] == {"unit": "14"} and mine[0]["anchor"] == "phone"
        stranger = _user("stranger", phone=OTHER_PHONE)
        assert _client(stranger).get(f"{BASE}/me/invitations").json() == []
        refused = _client(stranger).post(f"{BASE}/me/invitations/{inv.pk}/accept")
        assert refused.status_code == 404
        resp = client.post(f"{BASE}/me/invitations/{inv.pk}/accept")
        assert resp.status_code == 200, resp.content
        assert WorkspaceMember.objects.filter(workspace=ws, user=invitee).exists()
        again = client.post(f"{BASE}/me/invitations/{inv.pk}/accept")
        assert again.status_code == 400

    def test_decline_by_token_sends_no_receipt_to_a_phone(self, org, letters, api_client):
        ws, owner = org
        inv = _phone_invite(ws, owner)
        letters.clear()
        resp = api_client.post(f"{BASE}/invitations/{inv.token}/decline")
        assert resp.status_code == 204
        types = [t for t, _ in letters]
        assert services.NOTIFICATION_INVITATION_DECLINE_CONFIRMED not in types
        notice = [k for t, k in letters if t == services.NOTIFICATION_INVITATION_DECLINED]
        assert notice and notice[0]["variables"]["invitee_email"] == PHONE

    def test_resend_cooldown_is_keyed_on_the_phone(self, org, letters):
        ws, owner = org
        inv = _phone_invite(ws, owner)
        _phone_invite(ws, owner, phone=OTHER_PHONE)
        assert services.resend_cooldown_remaining(inv) > 0
        other = WorkspaceInvitation.objects.get(phone=OTHER_PHONE)
        WorkspaceInvitation.objects.filter(pk=other.pk).update(last_sent_at=None)
        other.refresh_from_db()
        assert services.resend_cooldown_remaining(other) == 0
        with pytest.raises(services.InvitationResendCooldown):
            services.resend_invitation(invitation=inv)

    def test_the_admin_list_searches_phones(self, org):
        ws, owner = org
        _phone_invite(ws, owner)
        rows = _client(owner).get(
            f"{BASE}/{ws.id}/invitations", {"search": "999123"}
        ).json()["items"]
        assert [r["phone"] for r in rows] == [PHONE]


# ---------------------------------------------------------------------------
# Join code
# ---------------------------------------------------------------------------


def _rotate(client, ws):
    return client.post(f"{BASE}/{ws.id}/join-code/rotate")


@pytest.mark.django_db
class TestJoinCode:
    def test_off_by_default_and_rotatable_by_the_capability_holder(self, org):
        ws, owner = org
        assert ws.join_code is None
        client = _client(owner)
        assert client.get(f"{BASE}/{ws.id}/join-code").json() == {"join_code": None}
        first = _rotate(client, ws).json()["join_code"]
        assert len(first) == 8 and set(first) <= set(services.JOIN_CODE_ALPHABET)
        second = _rotate(client, ws).json()["join_code"]
        assert second != first
        ws.refresh_from_db()
        assert ws.join_code == second

    def test_a_member_without_the_capability_cannot_see_or_rotate_it(self, org):
        ws, owner = org
        plain = _user("plain")
        WorkspaceMember.objects.create(
            workspace=ws, user=plain, role=Role.MEMBER, accepted_at=ws.created_at
        )
        for resp in (_client(plain).get(f"{BASE}/{ws.id}/join-code"), _rotate(_client(plain), ws)):
            assert resp.status_code == 403
            assert ERR_403_MISSING_CAPABILITY in resp.content.decode()

    def test_lookup_reveals_only_the_public_preview(self, org):
        ws, owner = org
        code = _rotate(_client(owner), ws).json()["join_code"]
        stranger = _user("stranger")
        resp = _client(stranger).get(f"{BASE}/join-codes/{code[:4].lower()}-{code[4:]}")
        assert resp.status_code == 200
        assert resp.json() == {
            "workspace_id": str(ws.id), "workspace_name": "Pine Hill", "access": "guest",
        }

    def test_an_old_or_disabled_code_is_the_same_404_as_an_unknown_one(self, org):
        ws, owner = org
        client = _client(owner)
        old = _rotate(client, ws).json()["join_code"]
        _rotate(client, ws)
        stranger = _client(_user("stranger"))
        assert stranger.get(f"{BASE}/join-codes/{old}").status_code == 404
        assert client.delete(f"{BASE}/{ws.id}/join-code").status_code == 204
        ws.refresh_from_db()
        assert ws.join_code is None
        resp = stranger.get(f"{BASE}/join-codes/ZZZZZZZZ")
        assert resp.status_code == 404
        assert ERR_404_JOIN_CODE_NOT_FOUND in resp.content.decode()

    def test_lookup_is_throttled_per_account(self, org):
        from django.core.cache import cache

        ws, owner = org
        code = _rotate(_client(owner), ws).json()["join_code"]
        cache.clear()
        client = _client(_user("prober"))
        with override_settings(STAPEL_WORKSPACES={**HOOKS, "JOIN_CODE_THROTTLE": "2/min"}):
            codes = [client.get(f"{BASE}/join-codes/{code}").status_code for _ in range(3)]
        assert codes == [200, 200, 429]
        cache.clear()


# ---------------------------------------------------------------------------
# Join requests
# ---------------------------------------------------------------------------


@pytest.fixture
def coded(org):
    ws, owner = org
    code = services.rotate_join_code(workspace=ws, actor=owner)
    ws.refresh_from_db()
    return ws, owner, code


def _submit(client, code, payload=None):
    return client.post(
        f"{BASE}/join-requests",
        {"join_code": code, "payload": payload if payload is not None else {"unit": " 14 "}},
        format="json",
    )


@pytest.mark.django_db
class TestJoinRequestSubmit:
    def test_submit_stores_the_validated_payload_and_emits(self, coded, capture):
        ws, _, code = coded
        events = capture("workspace.join_request_submitted")
        requester = _user("requester", phone=PHONE)
        resp = _submit(_client(requester), code)
        assert resp.status_code == 201, resp.content
        body = resp.json()
        assert body["status"] == "pending" and body["workspace_name"] == "Pine Hill"
        assert body["payload"] == {"unit": "14", "checked": True}
        assert [e.payload for e in events] == [{
            "workspace_id": str(ws.id), "join_request_id": body["id"],
            "user_id": str(requester.pk),
        }]
        _valid(events[0].payload, "workspace.join_request_submitted")

    def test_a_retried_submit_is_the_same_request_and_a_different_one_conflicts(self, coded):
        _, _, code = coded
        client = _client(_user("requester"))
        first = _submit(client, code)
        again = _submit(client, code)
        assert again.status_code == 200 and again.json()["id"] == first.json()["id"]
        other = _submit(client, code, {"unit": "15"})
        assert other.status_code == 409
        assert ERR_409_JOIN_REQUEST_PENDING in other.content.decode()
        assert JoinRequest.objects.count() == 1

    def test_one_pending_per_workspace_and_user_is_a_database_rule(self, coded):
        ws, _, _ = coded
        requester = _user("requester")
        JoinRequest.objects.create(workspace=ws, user=requester)
        with pytest.raises(IntegrityError), transaction.atomic():
            JoinRequest.objects.create(workspace=ws, user=requester)
        # A decided request does not block a new one.
        JoinRequest.objects.filter(workspace=ws).update(status=JoinRequestStatus.DECLINED)
        JoinRequest.objects.create(workspace=ws, user=requester)

    def test_a_lost_insert_race_is_answered_from_the_winners_row(self, coded, monkeypatch):
        from stapel_workspaces.models import JoinRequestQuerySet

        ws, _, _ = coded
        requester = _user("requester")
        real_pending = JoinRequestQuerySet.pending
        winner = {}

        def racing_pending(qs):
            # The competing submit commits inside the window between this
            # submit's pending-read (which therefore sees nothing) and its
            # insert, which then meets the unique index.
            if not winner:
                winner["row"] = JoinRequest.objects.create(
                    workspace=ws, user=requester, payload={"unit": "14", "checked": True}
                )
                return qs.none()
            return real_pending(qs)

        monkeypatch.setattr(JoinRequestQuerySet, "pending", racing_pending)
        jr, created = services.submit_join_request(
            workspace=ws, user=requester, payload={"unit": "14"}
        )
        assert (jr.pk, created) == (winner["row"].pk, False)
        assert JoinRequest.objects.filter(workspace=ws, user=requester).count() == 1

    def test_a_member_cannot_file_one(self, coded):
        _, owner, code = coded
        resp = _submit(_client(owner), code)
        assert resp.status_code == 400
        assert ERR_400_ALREADY_MEMBER in resp.content.decode()

    def test_the_validator_refuses_in_the_hosts_words(self, coded):
        _, _, code = coded
        HOOK_MODE["validator"] = "refuse"
        resp = _submit(_client(_user("requester")), code, {"unit": "999"})
        assert resp.status_code == 400
        assert "error.400.unit_unknown" in resp.content.decode()
        assert not JoinRequest.objects.exists()

    def test_unknown_code(self, coded):
        resp = _submit(_client(_user("requester")), "NOPE1234")
        assert resp.status_code == 404


def _approve(client, ws, jr_id, **body):
    return client.post(
        f"{BASE}/{ws.id}/join-requests/{jr_id}/approve", body, format="json"
    )


@pytest.fixture
def filed(coded):
    ws, owner, code = coded
    requester = _user("requester")
    jr_id = _submit(_client(requester), code).json()["id"]
    return ws, owner, requester, JoinRequest.objects.get(pk=jr_id)


@pytest.mark.django_db
class TestJoinRequestDecision:
    def test_approve_creates_the_member_runs_the_hook_and_emits(self, filed, capture):
        ws, owner, requester, jr = filed
        approved = capture("workspace.join_request_approved")
        joined = capture("workspace.member_joined")
        resp = _approve(_client(owner), ws, jr.pk)
        assert resp.status_code == 200, resp.content
        assert resp.json()["status"] == "approved" and resp.json()["role"] == "member"
        member = WorkspaceMember.objects.get(workspace=ws, user=requester)
        assert member.role == "member" and member.accepted_at is not None
        assert HOOK_CALLS[-1] == (
            "approve", {"unit": "14", "checked": True}, member.pk, owner.pk, True,
        )
        assert [e.payload["user_id"] for e in joined] == [str(requester.pk)]
        _valid(approved[0].payload, "workspace.join_request_approved")
        assert approved[0].payload["member_created"] is True

    def test_approving_twice_joins_nobody_twice(self, filed):
        ws, owner, requester, jr = filed
        client = _client(owner)
        assert _approve(client, ws, jr.pk).status_code == 200
        again = _approve(client, ws, jr.pk)
        assert again.status_code == 409
        assert ERR_409_JOIN_REQUEST_NOT_PENDING in again.content.decode()
        assert WorkspaceMember.objects.filter(workspace=ws, user=requester).count() == 1
        assert [c[0] for c in HOOK_CALLS].count("approve") == 1

    def test_an_approval_racing_a_withdrawal_creates_nothing(self, filed):
        ws, owner, requester, jr = filed
        stale = JoinRequest.objects.get(pk=jr.pk)
        services.cancel_join_request(join_request=jr, user=requester)
        with pytest.raises(services.JoinRequestNotPending):
            services.approve_join_request(join_request=stale, actor=owner, role="member")
        assert not WorkspaceMember.objects.filter(workspace=ws, user=requester).exists()

    def test_a_failing_approve_hook_rolls_back_member_and_decision(self, filed, capture):
        ws, owner, requester, jr = filed
        approved = capture("workspace.join_request_approved")
        HOOK_MODE["approve"] = "boom"
        with pytest.raises(RuntimeError):
            services.approve_join_request(join_request=jr, actor=owner, role="member")
        assert not WorkspaceMember.objects.filter(workspace=ws, user=requester).exists()
        jr.refresh_from_db()
        assert jr.status == JoinRequestStatus.PENDING and jr.decided_by_id is None
        assert approved == []

    def test_a_refusing_approve_hook_answers_the_host_key(self, filed):
        ws, owner, requester, jr = filed
        HOOK_MODE["approve"] = "refuse"
        resp = _approve(_client(owner), ws, jr.pk)
        assert resp.status_code == 409
        assert "error.409.unit_taken" in resp.content.decode()
        assert not WorkspaceMember.objects.filter(workspace=ws, user=requester).exists()
        jr.refresh_from_db()
        assert jr.status == JoinRequestStatus.PENDING

    def test_role_is_held_to_the_registry_and_the_approvers_rank(self, filed):
        ws, owner, requester, jr = filed
        admin = _user("admin")
        WorkspaceMember.objects.create(
            workspace=ws, user=admin, role=Role.ADMIN, accepted_at=ws.created_at
        )
        assert _approve(_client(owner), ws, jr.pk, role="owner").status_code == 400
        with override_settings(STAPEL_WORKSPACES={
            **HOOKS,
            "ROLES": {"chair": {"rank": 350, "capabilities": ["*"]}},
        }):
            assert _approve(_client(admin), ws, jr.pk, role="chair").status_code == 403
            assert _approve(_client(admin), ws, jr.pk, role="viewer").status_code == 200
        assert WorkspaceMember.objects.get(workspace=ws, user=requester).role == "viewer"

    def test_deciding_needs_the_capability(self, filed):
        ws, _, requester, jr = filed
        plain = _user("plain")
        WorkspaceMember.objects.create(
            workspace=ws, user=plain, role=Role.MEMBER, accepted_at=ws.created_at
        )
        for path in ("approve", "decline"):
            resp = _client(plain).post(f"{BASE}/{ws.id}/join-requests/{jr.pk}/{path}")
            assert resp.status_code == 403
        assert _client(plain).get(f"{BASE}/{ws.id}/join-requests").status_code == 403

    def test_decline_with_a_reason_the_requester_reads(self, filed, capture):
        ws, owner, requester, jr = filed
        declined = capture("workspace.join_request_declined")
        resp = _client(owner).post(
            f"{BASE}/{ws.id}/join-requests/{jr.pk}/decline",
            {"reason": "Unit 14 has an owner"},
            format="json",
        )
        assert resp.status_code == 200
        mine = _client(requester).get(f"{BASE}/me/join-requests/{jr.pk}").json()
        assert (mine["status"], mine["reason"]) == ("declined", "Unit 14 has an owner")
        assert mine["decided_by_id"] == str(owner.pk)
        _valid(declined[0].payload, "workspace.join_request_declined")

    def test_the_requester_cancels_and_nobody_else_can(self, filed, capture):
        ws, owner, requester, jr = filed
        cancelled = capture("workspace.join_request_cancelled")
        resp = _client(owner).post(f"{BASE}/me/join-requests/{jr.pk}/cancel")
        assert resp.status_code == 404
        assert ERR_404_JOIN_REQUEST_NOT_FOUND in resp.content.decode()
        resp = _client(requester).post(f"{BASE}/me/join-requests/{jr.pk}/cancel")
        assert resp.status_code == 200 and resp.json()["status"] == "cancelled"
        _valid(cancelled[0].payload, "workspace.join_request_cancelled")
        again = _client(requester).post(f"{BASE}/me/join-requests/{jr.pk}/cancel")
        assert again.status_code == 409

    def test_the_admin_list_filters_by_status(self, filed):
        ws, owner, requester, jr = filed
        client = _client(owner)
        pending = client.get(f"{BASE}/{ws.id}/join-requests").json()["items"]
        assert [r["id"] for r in pending] == [str(jr.pk)]
        assert pending[0]["payload"] == {"unit": "14", "checked": True}
        _approve(client, ws, jr.pk)
        assert client.get(f"{BASE}/{ws.id}/join-requests").json()["items"] == []
        approved = client.get(
            f"{BASE}/{ws.id}/join-requests", {"status": "approved"}
        ).json()["items"]
        assert [r["id"] for r in approved] == [str(jr.pk)]

    def test_another_workspaces_request_is_the_same_404(self, filed):
        ws, owner, requester, jr = filed
        other = services.create_workspace(user=owner, name="Elsewhere", type="work")
        resp = _approve(_client(owner), other, jr.pk)
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Access state
# ---------------------------------------------------------------------------


def _access(user, ws=None):
    params = {"workspace_id": str(ws.id)} if ws else {}
    return _client(user).get(f"{BASE}/me/access", params).json()


@pytest.mark.django_db
class TestAccessState:
    def test_guest_pending_member_revoked(self, coded):
        ws, owner, code = coded
        person = _user("person")
        body = _access(person)
        assert body == {"is_guest": True, "workspaces": []}
        assert _access(person, ws)["workspaces"][0]["state"] == "guest"

        jr_id = _submit(_client(person), code).json()["id"]
        entry = _access(person, ws)["workspaces"][0]
        assert (entry["state"], entry["join_request_id"]) == ("pending", jr_id)

        _approve(_client(owner), ws, jr_id)
        body = _access(person)
        assert body["is_guest"] is False
        assert [e["state"] for e in body["workspaces"]] == ["member"]

        member = WorkspaceMember.objects.get(workspace=ws, user=person)
        services.remove_member(member=member, actor=owner)
        body = _access(person)
        assert body["is_guest"] is True
        assert [e["state"] for e in body["workspaces"]] == ["revoked"]

    def test_leaving_on_ones_own_leaves_no_revoked_trace(self, org):
        ws, owner = org
        person = _user("person")
        member = WorkspaceMember.objects.create(
            workspace=ws, user=person, role=Role.MEMBER, accepted_at=ws.created_at
        )
        services.remove_member(member=member, actor=person)
        assert _access(person)["workspaces"] == []

    def test_an_invitation_naming_the_verified_phone_reads_invited(self, org):
        ws, owner = org
        inv = _phone_invite(ws, owner)
        person = _user("person", phone=PHONE)
        entry = _access(person)["workspaces"][0]
        assert (entry["state"], entry["invitation_id"]) == ("invited", str(inv.pk))

    def test_suspension_reads_suspended(self, org):
        ws, owner = org
        from django.utils import timezone

        person = _user("person")
        WorkspaceMember.objects.create(
            workspace=ws, user=person, role=Role.MEMBER,
            accepted_at=ws.created_at, suspended_at=timezone.now(),
            suspension_reason="no_mfa",
        )
        assert [e["state"] for e in _access(person)["workspaces"]] == ["suspended"]


@pytest.mark.django_db
def test_account_erasure_removes_join_requests_and_removal_traces(filed):
    from stapel_workspaces.erasure import erase_account

    ws, owner, requester, jr = filed
    services.approve_join_request(join_request=jr, actor=owner, role="member")
    member = WorkspaceMember.objects.get(workspace=ws, user=requester)
    services.remove_member(member=member, actor=owner)
    counts = erase_account(requester.pk)
    assert counts["join_requests"] == 1 and counts["member_removals"] == 1
    owner_counts = erase_account(owner.pk)
    assert owner_counts["join_request_decisions_anonymized"] == 0


@pytest.mark.django_db
def test_a_hook_path_that_does_not_import_fails_the_boot_check():
    from stapel_workspaces.checks import check_entry_hooks

    with override_settings(STAPEL_WORKSPACES={"INVITATION_ACCEPT_HOOK": "nowhere.at.all"}):
        assert [e.id for e in check_entry_hooks(None)] == ["stapel_workspaces.E012"]
    with override_settings(STAPEL_WORKSPACES={}):
        assert check_entry_hooks(None) == []
