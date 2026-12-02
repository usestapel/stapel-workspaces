"""Tests for the package-level public API (__all__, lazy PEP 562 exports)
and the serializer seams on the API views."""

import pytest
from rest_framework.test import APIRequestFactory, force_authenticate

import stapel_workspaces


class TestPublicAPI:
    def test_all_matches_exports(self):
        assert sorted(stapel_workspaces.__all__) == sorted(
            [
                "create_workspace",
                "ensure_personal_workspace",
                "create_invitation",
                "accept_invitation",
                "decline_invitation",
                "issue_invitation_login_grant",
                "provision_member",
                "suspend_member",
                "unsuspend_member",
                "security_settings_for",
                "resolve_landing_workspace",
                "submit_join_request",
                "approve_join_request",
                "decline_join_request",
                "cancel_join_request",
                "rotate_join_code",
                "access_states",
                "HookRefused",
                "EVENT_WORKSPACE_JOIN_REQUEST_SUBMITTED",
                "EVENT_WORKSPACE_JOIN_REQUEST_APPROVED",
                "EVENT_WORKSPACE_JOIN_REQUEST_DECLINED",
                "EVENT_WORKSPACE_JOIN_REQUEST_CANCELLED",
                "CHECK_MEMBERSHIP",
                "check_membership",
                "CHECK_CAPABILITY",
                "check_capability",
                "effective_roles",
                "capabilities_for",
                "role_has_capability",
                "has_capability",
                "require_capability",
                "members_of",
                "holders_of",
                "members_holding",
                "connectors_allowed_for",
                "CHECK_MEMBERSHIPS",
                "CHECK_CAPABILITIES",
                "USER_WORKSPACES",
                "is_guest",
                "has_active_mandate",
                "check_org_entitlement",
                "EntitlementResult",
                "EVENT_WORKSPACE_PERSONAL_CREATED",
                "EVENT_WORKSPACE_MEMBER_REMOVED",
                "EVENT_WORKSPACE_MEMBER_ROLE_CHANGED",
                "EVENT_WORKSPACE_MEMBER_PROVISIONED",
                "EVENT_WORKSPACE_MEMBER_SUSPENDED",
                "EVENT_WORKSPACE_MEMBER_UNSUSPENDED",
                "WorkspacesGDPRProvider",
            ]
        )

    def test_lazy_exports_resolve(self):
        from stapel_workspaces import functions, gdpr, services

        assert stapel_workspaces.create_workspace is services.create_workspace
        assert (
            stapel_workspaces.ensure_personal_workspace
            is services.ensure_personal_workspace
        )
        assert stapel_workspaces.create_invitation is services.create_invitation
        assert stapel_workspaces.accept_invitation is services.accept_invitation
        assert stapel_workspaces.check_membership is functions.check_membership
        assert (
            stapel_workspaces.CHECK_MEMBERSHIP == "workspaces.check_membership"
        )
        assert stapel_workspaces.check_capability is functions.check_capability
        assert (
            stapel_workspaces.CHECK_CAPABILITY == "workspaces.check_capability"
        )
        from stapel_workspaces import capabilities, entitlements, permissions

        assert stapel_workspaces.effective_roles is capabilities.effective_roles
        assert stapel_workspaces.has_capability is permissions.has_capability
        assert (
            stapel_workspaces.require_capability is permissions.require_capability
        )
        assert stapel_workspaces.is_guest is permissions.is_guest
        assert (
            stapel_workspaces.has_active_mandate is permissions.has_active_mandate
        )
        assert (
            stapel_workspaces.resolve_landing_workspace
            is services.resolve_landing_workspace
        )
        assert (
            stapel_workspaces.check_org_entitlement
            is entitlements.check_org_entitlement
        )
        assert (
            stapel_workspaces.WorkspacesGDPRProvider
            is gdpr.WorkspacesGDPRProvider
        )

    def test_dir_lists_exports(self):
        assert set(stapel_workspaces.__all__) <= set(dir(stapel_workspaces))

    def test_unknown_attribute_raises(self):
        with pytest.raises(AttributeError):
            stapel_workspaces.does_not_exist


@pytest.mark.django_db
class TestSerializerSeams:
    def test_subclass_can_swap_response_serializer(self, user):
        """A view subclass overriding response_serializer_class changes the
        payload without touching the method bodies.

        The member list is anchor-paginated: the per-item response serializer
        (``MemberResponseSerializer``) is the seam, mirroring the ETALON
        modules, and the body is the anchor envelope (``items`` + cursor meta).
        """
        from stapel_workspaces.serializers import MemberResponseSerializer
        from stapel_workspaces.views import MemberDetailView, MemberListView

        class StampedSerializer(MemberResponseSerializer):
            def to_representation(self, instance):
                data = super().to_representation(instance)
                data["swapped"] = True
                return data

        class StampedMemberListView(MemberListView):
            response_serializer_class = StampedSerializer

        ws = stapel_workspaces.create_workspace(user=user, name="Seams")

        factory = APIRequestFactory()
        request = factory.get("/x/members")
        force_authenticate(request, user=user)
        resp = StampedMemberListView.as_view()(request, workspace_id=ws.id)
        assert resp.status_code == 200
        assert len(resp.data["items"]) == 1
        assert resp.data["items"][0]["swapped"] is True

        # Defaults are exposed as class attributes on every view.
        assert (
            MemberDetailView().get_request_serializer_class()
            is MemberDetailView.request_serializer_class
        )
        assert (
            MemberDetailView().get_response_serializer_class()
            is MemberDetailView.response_serializer_class
        )
