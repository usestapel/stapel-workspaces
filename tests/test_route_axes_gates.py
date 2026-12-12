"""What an axis that is off still refuses where a route is not the only door.

The URLconf drops a switched-off block (``test_surface_by_config.py``). These
tests pin the layers behind it, through the suite's mount (every route on),
the way a host that force-mounts a block or calls the services directly
would meet them:

* phone invitations off: the invite request refuses ``phones`` with a key
  on that field and answers a request without emails as an email-only
  endpoint does, a phone invitation is not accepted by id, every service entry point refuses a phone anchor, a resend of a phone
  invitation stored earlier is refused, and no SMS is requested;
* join codes off: a stored ``Workspace.join_code`` admits nobody;
* ``me/access`` reports only the features that are on;
* the boot checks for combinations that cannot work.
"""
import pytest
from django.core import checks as dj_checks
from django.test import override_settings

from stapel_workspaces import checks, services
from stapel_workspaces.errors import (
    ERR_400_PHONE_INVITATIONS_DISABLED,
    ERR_404_JOIN_CODE_NOT_FOUND,
)
from stapel_workspaces.models import Role, WorkspaceInvitation

from .test_membership_entry import (
    BASE,
    HOOKS,
    PHONE,
    _access,
    _client,
    _phone_invite,
    _submit,
    _user,
)

PHONE_OFF = {"WORKSPACES_PHONE_INVITATIONS": False}
JOIN_OFF = {"WORKSPACES_JOIN_CODES": False}


@pytest.fixture
def org(db):
    owner = _user("owner")
    ws = services.create_workspace(user=owner, name="Pine Hill", type="work")
    return ws, owner


@pytest.fixture
def texts(monkeypatch):
    sent = []
    monkeypatch.setattr(
        "stapel_core.notifications.request_notification",
        lambda notification_type, **kwargs: sent.append(notification_type) or True,
    )
    return sent


def _phone_rows():
    return WorkspaceInvitation.objects.exclude(phone="").count()


# ---------------------------------------------------------------------------
# Phone invitations off
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestPhoneInvitationsOff:
    def test_the_invite_request_refuses_phones_with_its_key(self, org, texts):
        ws, owner = org
        with override_settings(STAPEL_WORKSPACES=PHONE_OFF):
            resp = _client(owner).post(
                f"{BASE}/{ws.id}/members/invite",
                {"emails": ["a@example.com"], "phones": [PHONE], "role": "member"},
                format="json",
            )
        assert resp.status_code == 400, resp.content
        assert resp.json() == {"phones": [ERR_400_PHONE_INVITATIONS_DISABLED]}
        assert WorkspaceInvitation.objects.filter(workspace=ws).count() == 0
        assert texts == []

    @pytest.mark.parametrize("body,answer", [
        ({}, {"emails": ["This field is required."]}),
        ({"role": "member"}, {"emails": ["This field is required."]}),
        ({"emails": []}, {"emails": ["At least one email is required"]}),
        ({"emails": [], "phones": []}, {"emails": ["At least one email is required"]}),
    ])
    def test_a_request_without_emails_gets_the_email_only_answer(self, org, body, answer):
        ws, owner = org
        with override_settings(STAPEL_WORKSPACES=PHONE_OFF):
            resp = _client(owner).post(f"{BASE}/{ws.id}/members/invite", body, format="json")
        assert resp.status_code == 400
        assert resp.json() == answer

    @pytest.mark.parametrize("body", [{}, {"emails": []}])
    def test_on_a_request_without_anchors_names_both(self, org, body):
        ws, owner = org
        with override_settings(STAPEL_WORKSPACES={"WORKSPACES_PHONE_INVITATIONS": True}):
            resp = _client(owner).post(f"{BASE}/{ws.id}/members/invite", body, format="json")
        assert resp.status_code == 400
        assert resp.json() == {"non_field_errors": ["At least one email or phone is required"]}

    def test_a_phone_invitation_is_not_accepted_by_id(self, org):
        ws, owner = org
        inv = _phone_invite(ws, owner)
        invitee = _user("invitee", phone=PHONE)
        with override_settings(STAPEL_WORKSPACES={**PHONE_OFF, "WORKSPACES_MY_INVITATIONS": True}):
            resp = _client(invitee).post(f"{BASE}/me/invitations/{inv.pk}/accept")
        assert resp.status_code == 404, resp.content
        inv.refresh_from_db()
        assert inv.accepted_at is None

    def test_an_email_invitation_still_goes_and_an_empty_phones_list_is_harmless(self, org, texts):
        ws, owner = org
        with override_settings(STAPEL_WORKSPACES=PHONE_OFF):
            resp = _client(owner).post(
                f"{BASE}/{ws.id}/members/invite",
                {"emails": ["a@example.com"], "phones": [], "role": "member",
                 "payload": {"unit": "14"}},
                format="json",
            )
        assert resp.status_code == 201, resp.content
        inv = WorkspaceInvitation.objects.get(workspace=ws)
        assert (inv.email, inv.phone, inv.payload) == ("a@example.com", "", {"unit": "14"})

    def test_phones_alone_is_refused_not_read_as_an_empty_request(self, org):
        ws, owner = org
        with override_settings(STAPEL_WORKSPACES=PHONE_OFF):
            resp = _client(owner).post(
                f"{BASE}/{ws.id}/members/invite",
                {"phones": [PHONE], "role": "member"}, format="json",
            )
        assert resp.status_code == 400
        assert resp.json() == {"phones": [ERR_400_PHONE_INVITATIONS_DISABLED]}

    def test_every_service_entry_point_refuses_a_phone_anchor(self, org, texts):
        ws, owner = org
        with override_settings(STAPEL_WORKSPACES=PHONE_OFF):
            with pytest.raises(services.PhoneInvitationsDisabled):
                services.create_invitation(
                    workspace=ws, phone=PHONE, role=Role.MEMBER, invited_by=owner
                )
            with pytest.raises(services.PhoneInvitationsDisabled):
                services.invite_members(
                    workspace=ws, emails=["a@example.com"], phones=[PHONE],
                    role=Role.MEMBER, invited_by=owner,
                )
        assert _phone_rows() == 0
        # The batch is all or nothing: the email of the refused batch is not invited.
        assert WorkspaceInvitation.objects.filter(workspace=ws).count() == 0
        assert texts == []

    def test_a_phone_invitation_stored_earlier_is_not_texted_again(self, org, texts):
        ws, owner = org
        inv = _phone_invite(ws, owner)
        WorkspaceInvitation.objects.filter(pk=inv.pk).update(last_sent_at=None)
        texts.clear()
        with override_settings(STAPEL_WORKSPACES=PHONE_OFF):
            resp = _client(owner).post(f"{BASE}/{ws.id}/invitations/{inv.pk}/resend")
            with pytest.raises(services.PhoneInvitationsDisabled):
                services.resend_invitation(invitation=inv)
            services._send_invitation_notification(inv)
        assert resp.status_code == 400, resp.content
        assert ERR_400_PHONE_INVITATIONS_DISABLED in resp.content.decode()
        assert texts == []
        inv.refresh_from_db()
        assert inv.last_sent_at is None

    def test_on_the_same_requests_create_and_text(self, org, texts):
        ws, owner = org
        resp = _client(owner).post(
            f"{BASE}/{ws.id}/members/invite",
            {"phones": [PHONE], "role": "member"}, format="json",
        )
        assert resp.status_code == 201, resp.content
        assert _phone_rows() == 1
        assert texts == [services.NOTIFICATION_INVITATION_PHONE]


# ---------------------------------------------------------------------------
# Join codes off
# ---------------------------------------------------------------------------


@pytest.fixture
def coded(org):
    ws, owner = org
    code = services.rotate_join_code(workspace=ws, actor=owner)
    return ws, owner, code


@pytest.mark.django_db
class TestJoinCodesOff:
    def test_a_stored_code_admits_nobody(self, coded):
        ws, owner, code = coded
        person = _client(_user("person"))
        with override_settings(STAPEL_WORKSPACES=JOIN_OFF):
            assert services.workspace_by_join_code(code) is None
            lookup = person.get(f"{BASE}/join-codes/{code}")
            submit = _submit(person, code)
        assert lookup.status_code == 404
        assert ERR_404_JOIN_CODE_NOT_FOUND in lookup.content.decode()
        assert submit.status_code == 404
        assert ERR_404_JOIN_CODE_NOT_FOUND in submit.content.decode()
        # The code itself is kept: turning the axis back on restores it.
        assert services.workspace_by_join_code(code) == ws

    def test_no_remaining_route_takes_a_code(self):
        from .surface_helpers import surface

        with surface({}) as s:
            assert [r for r in s.routes if "join" in r] == []


# ---------------------------------------------------------------------------
# me/access reports only what is on
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestAccessReportsOnlyWhatIsOn:
    def _standing(self, coded):
        """An email invitation, a phone invitation and a pending join request,
        each in its own workspace, all naming one person."""
        ws, owner, code = coded
        person = _user("person", phone=PHONE)
        person.is_email_verified = True
        person.save(update_fields=["is_email_verified"])
        jr_id = _submit(_client(person), code).json()["id"]
        email_ws = services.create_workspace(user=owner, name="Email Space", type="work")
        services.create_invitation(
            workspace=email_ws, email=person.email, role=Role.MEMBER, invited_by=owner
        )
        phone_ws = services.create_workspace(user=owner, name="Phone Space", type="work")
        _phone_invite(phone_ws, owner)
        return person, jr_id

    def _states(self, person, config):
        with override_settings(STAPEL_WORKSPACES=config):
            body = _access(person)
        return {e["workspace_name"]: e["state"] for e in body["workspaces"]}

    def test_everything_on(self, coded):
        person, _ = self._standing(coded)
        assert self._states(person, {}) == {
            "Pine Hill": "pending", "Email Space": "invited", "Phone Space": "invited",
        }

    def test_only_join_codes(self, coded):
        person, _ = self._standing(coded)
        states = self._states(person, {
            "WORKSPACES_MY_INVITATIONS": False, "WORKSPACES_PHONE_INVITATIONS": False,
        })
        assert states == {"Pine Hill": "pending"}

    def test_only_my_invitations(self, coded):
        person, _ = self._standing(coded)
        states = self._states(person, {
            "WORKSPACES_JOIN_CODES": False, "WORKSPACES_PHONE_INVITATIONS": False,
        })
        assert states == {"Email Space": "invited"}

    def test_only_phone_invitations(self, coded):
        person, _ = self._standing(coded)
        states = self._states(person, {
            "WORKSPACES_JOIN_CODES": False, "WORKSPACES_MY_INVITATIONS": False,
        })
        assert states == {"Phone Space": "invited"}

    def test_my_invitations_without_phone_lists_no_phone_invitation(self, coded):
        person, _ = self._standing(coded)
        with override_settings(STAPEL_WORKSPACES=PHONE_OFF):
            mine = _client(person).get(f"{BASE}/me/invitations").json()
        assert [i["anchor"] for i in mine] == ["email"]


# ---------------------------------------------------------------------------
# Boot checks
# ---------------------------------------------------------------------------


def _ids(found):
    return [f.id for f in found]


HOOK = HOOKS["JOIN_REQUEST_VALIDATOR"]


@pytest.mark.parametrize("axis", ["WORKSPACES_PHONE_INVITATIONS", "WORKSPACES_MY_INVITATIONS"])
def test_an_invitation_feature_without_invitations_is_an_error(axis):
    others = {a: False for a in ("WORKSPACES_PHONE_INVITATIONS", "WORKSPACES_MY_INVITATIONS")}
    with override_settings(STAPEL_WORKSPACES={**others, axis: True, "WORKSPACES_INVITATIONS": False}):
        found = checks.check_route_axes(None)
    errors = [f for f in found if f.id == "stapel_workspaces.E013"]
    assert len(errors) == 1 and axis in errors[0].msg
    assert errors[0].level == dj_checks.ERROR
    with override_settings(STAPEL_WORKSPACES={**others, axis: True, "WORKSPACES_INVITATIONS": True}):
        assert "stapel_workspaces.E013" not in _ids(checks.check_route_axes(None))
    with override_settings(STAPEL_WORKSPACES={**others, "WORKSPACES_INVITATIONS": False}):
        assert "stapel_workspaces.E013" not in _ids(checks.check_route_axes(None))


@pytest.mark.parametrize("hook", ["JOIN_REQUEST_VALIDATOR", "JOIN_REQUEST_APPROVE_HOOK"])
def test_a_join_request_hook_with_join_codes_off_is_an_error_naming_both(hook):
    with override_settings(STAPEL_WORKSPACES={hook: HOOK, "WORKSPACES_JOIN_CODES": False}):
        found = [f for f in checks.check_route_axes(None) if f.id == "stapel_workspaces.E014"]
    assert len(found) == 1 and found[0].level == dj_checks.ERROR
    assert hook in found[0].msg and "WORKSPACES_JOIN_CODES" in found[0].msg
    with override_settings(STAPEL_WORKSPACES={hook: HOOK, "WORKSPACES_JOIN_CODES": True}):
        assert "stapel_workspaces.E014" not in _ids(checks.check_route_axes(None))
    with override_settings(STAPEL_WORKSPACES={hook: None, "WORKSPACES_JOIN_CODES": False}):
        assert "stapel_workspaces.E014" not in _ids(checks.check_route_axes(None))


def test_a_hook_that_does_not_import_still_counts_as_configured():
    with override_settings(STAPEL_WORKSPACES={
        "JOIN_REQUEST_VALIDATOR": "no.such.module.hook", "WORKSPACES_JOIN_CODES": False,
    }):
        assert "stapel_workspaces.E014" in _ids(checks.check_route_axes(None))


@pytest.mark.parametrize("knob,value", [
    ("PROVISION_USER_CREDITS", 5),
    ("PROVISION_EMAIL_INITIAL_PASSWORD", True),
])
def test_a_provisioning_knob_with_provisioning_off_is_a_warning(knob, value):
    with override_settings(STAPEL_WORKSPACES={knob: value, "WORKSPACES_PROVISIONING": False}):
        found = [f for f in checks.check_route_axes(None) if f.id == "stapel_workspaces.W004"]
    assert len(found) == 1 and found[0].level == dj_checks.WARNING and knob in found[0].msg
    with override_settings(STAPEL_WORKSPACES={knob: value, "WORKSPACES_PROVISIONING": True}):
        assert "stapel_workspaces.W004" not in _ids(checks.check_route_axes(None))
    with override_settings(STAPEL_WORKSPACES={"WORKSPACES_PROVISIONING": False}):
        assert "stapel_workspaces.W004" not in _ids(checks.check_route_axes(None))


def test_the_shipped_defaults_raise_nothing():
    from .surface_helpers import shipped_defaults

    with shipped_defaults(), override_settings(STAPEL_WORKSPACES={}):
        assert checks.check_route_axes(None) == []


def test_the_sms_routing_warning_runs_only_with_phone_invitations_on(monkeypatch):
    pytest.importorskip("stapel_notifications")
    from django.apps import apps

    monkeypatch.setattr(apps, "is_installed", lambda name: True)
    monkeypatch.setattr("stapel_notifications.routing.get_routing", lambda name: None)
    with override_settings(STAPEL_WORKSPACES={"WORKSPACES_PHONE_INVITATIONS": True}):
        assert _ids(checks.check_phone_invitation_routed(None)) == ["stapel_workspaces.W003"]
    with override_settings(STAPEL_WORKSPACES={"WORKSPACES_PHONE_INVITATIONS": False}):
        assert checks.check_phone_invitation_routed(None) == []


@pytest.mark.django_db
def test_a_forced_my_invitations_block_works_by_its_own_rules(org):
    """``get_my_invitations_urls(enabled=True)`` with the axis off: the block
    has no service-level gate, so it lists and accepts; capabilities still
    says off and core reports the forced block (W001)."""
    import types

    from django.urls import include, path, resolve
    from rest_framework.test import APIRequestFactory, force_authenticate
    from stapel_core.django import surface as core_surface

    from stapel_workspaces import urls_v1

    from .surface_helpers import shipped_defaults

    ws, owner = org
    invitee = _user("invitee")
    invitee.is_email_verified = True
    invitee.save(update_fields=["is_email_verified"])
    inv = services.create_invitation(
        workspace=ws, email=invitee.email, role=Role.MEMBER, invited_by=owner
    )
    with shipped_defaults(), override_settings(STAPEL_WORKSPACES={}):
        module = types.ModuleType("_forced_my_invitations")
        module.urlpatterns = [path("ws/v1/", include(
            urls_v1.get_capabilities_urls() + urls_v1.get_my_invitations_urls(enabled=True)
        ))]
        found = [f.id for f in core_surface.check_surface()]

        def call(method, url):
            match = resolve(url, urlconf=module)
            request = getattr(APIRequestFactory(), method)(url, format="json")
            force_authenticate(request, user=invitee)
            return match.func(request, **match.kwargs)

        listed = call("get", "/ws/v1/me/invitations")
        accepted = call("post", f"/ws/v1/me/invitations/{inv.pk}/accept")
        caps = call("get", "/ws/v1/capabilities")
    assert core_surface.W001_BLOCK_MOUNTED_OFF in found
    assert listed.status_code == 200, listed.data
    assert str(inv.pk) in str(listed.data)
    assert accepted.status_code == 200, accepted.data
    assert caps.data["invitations"]["mine"] is False
