"""URL configuration for the workspaces app."""

from typing import NamedTuple

from django.urls import path

from .errors import WorkspacesErrorKeysView
from .views import (
    AccessView,
    JoinCodeLookupView,
    JoinCodeRotateView,
    JoinCodeView,
    JoinRequestApproveView,
    JoinRequestCreateView,
    JoinRequestDeclineView,
    MyInvitationAcceptView,
    MyInvitationListView,
    MyJoinRequestCancelView,
    MyJoinRequestDetailView,
    MyJoinRequestListView,
    WorkspaceJoinRequestListView,
    InstanceShapeView,
    WorkspaceAuditView,
    InternalMembershipView,
    InternalPersonalWorkspaceView,
    InvitationAcceptView,
    InvitationClaimView,
    InvitationDeclineView,
    InvitationPreviewView,
    InvitationResendView,
    InvitationNameView,
    InvitationRevokeView,
    MemberDetailView,
    MemberInviteView,
    MemberNameView,
    MemberPasswordResetView,
    MemberListView,
    MemberProvisionView,
    PreferredWorkspaceView,
    RoleListView,
    WorkspaceDetailView,
    WorkspaceInvitationListView,
    WorkspaceListCreateView,
)

urlpatterns = [
    path("", WorkspaceListCreateView.as_view(), name="workspace-list"),
    path("roles", RoleListView.as_view(), name="workspace-roles"),
    # Instance shape — public: read by someone who is no longer anyone to the workspace.
    path("instance", InstanceShapeView.as_view(), name="instance-shape"),
    # The caller's own stated home workspace — user-scoped, so it sits with
    # the other non-workspace routes above the `<uuid:workspace_id>` block.
    path(
        "me/preferred-workspace",
        PreferredWorkspaceView.as_view(),
        name="workspace-preferred",
    ),
    # Membership entry (0.41): the caller's own standing, invitations and
    # join requests — user-scoped, above the `<uuid:workspace_id>` block.
    path("me/access", AccessView.as_view(), name="workspace-access"),
    path("me/invitations", MyInvitationListView.as_view(), name="workspace-my-invitations"),
    path(
        "me/invitations/<uuid:invitation_id>/accept",
        MyInvitationAcceptView.as_view(),
        name="workspace-my-invitation-accept",
    ),
    path("me/join-requests", MyJoinRequestListView.as_view(), name="workspace-my-join-requests"),
    path(
        "me/join-requests/<uuid:join_request_id>",
        MyJoinRequestDetailView.as_view(),
        name="workspace-my-join-request",
    ),
    path(
        "me/join-requests/<uuid:join_request_id>/cancel",
        MyJoinRequestCancelView.as_view(),
        name="workspace-my-join-request-cancel",
    ),
    path("join-codes/<str:code>", JoinCodeLookupView.as_view(), name="workspace-join-code-lookup"),
    path("join-requests", JoinRequestCreateView.as_view(), name="workspace-join-request-create"),
    path("<uuid:workspace_id>", WorkspaceDetailView.as_view(), name="workspace-detail"),
    path(
        "<uuid:workspace_id>/join-code",
        JoinCodeView.as_view(),
        name="workspace-join-code",
    ),
    path(
        "<uuid:workspace_id>/join-code/rotate",
        JoinCodeRotateView.as_view(),
        name="workspace-join-code-rotate",
    ),
    path(
        "<uuid:workspace_id>/join-requests",
        WorkspaceJoinRequestListView.as_view(),
        name="workspace-join-request-list",
    ),
    path(
        "<uuid:workspace_id>/join-requests/<uuid:join_request_id>/approve",
        JoinRequestApproveView.as_view(),
        name="workspace-join-request-approve",
    ),
    path(
        "<uuid:workspace_id>/join-requests/<uuid:join_request_id>/decline",
        JoinRequestDeclineView.as_view(),
        name="workspace-join-request-decline",
    ),
    path(
        "<uuid:workspace_id>/members",
        MemberListView.as_view(),
        name="workspace-members",
    ),
    path(
        "<uuid:workspace_id>/audit",
        WorkspaceAuditView.as_view(),
        name="workspace-audit",
    ),
    path(
        "<uuid:workspace_id>/members/invite",
        MemberInviteView.as_view(),
        name="workspace-member-invite",
    ),
    path(
        "<uuid:workspace_id>/members/provision",
        MemberProvisionView.as_view(),
        name="workspace-member-provision",
    ),
    path(
        "<uuid:workspace_id>/members/<uuid:user_id>",
        MemberDetailView.as_view(),
        name="workspace-member-detail",
    ),
    # Administrative password reset (#110). Nested under the member so
    # the target is a member id in a workspace-scoped path, not a bare
    # user id: the endpoint acts on a MEMBERSHIP, and everything outside
    # that set answers with one identical 404.
    # Roster-side name correction: an owner/admin fixes how a person is
    # shown, without asking that person to do it. Suffix routes under the
    # member/invitation they act on — the target is a MEMBERSHIP and a
    # pending INVITATION of this workspace, never a bare user or invite id
    # (same scoping discipline as the password reset below).
    path(
        "<uuid:workspace_id>/members/<uuid:user_id>/name",
        MemberNameView.as_view(),
        name="workspace-member-name",
    ),
    path(
        "<uuid:workspace_id>/members/<uuid:user_id>/password/reset",
        MemberPasswordResetView.as_view(),
        name="workspace-member-password-reset",
    ),
    # Admin-side invitation surface (#109): who has not accepted, and the
    # two actions on such a row. Workspace-scoped and capability-gated —
    # distinct from the public, token-addressed `invitations/<token>`
    # routes below, which the invitee uses without a session.
    path(
        "<uuid:workspace_id>/invitations",
        WorkspaceInvitationListView.as_view(),
        name="workspace-invitation-list",
    ),
    path(
        "<uuid:workspace_id>/invitations/<uuid:invitation_id>/revoke",
        InvitationRevokeView.as_view(),
        name="workspace-invitation-revoke",
    ),
    path(
        "<uuid:workspace_id>/invitations/<uuid:invitation_id>/name",
        InvitationNameView.as_view(),
        name="workspace-invitation-name",
    ),
    path(
        "<uuid:workspace_id>/invitations/<uuid:invitation_id>/resend",
        InvitationResendView.as_view(),
        name="workspace-invitation-resend",
    ),
    path(
        "invitations/accept",
        InvitationAcceptView.as_view(),
        name="workspace-invitation-accept",
    ),
    # Public invite-flow surface (org-program spec §B2). Declared AFTER the
    # literal invitations/accept route so "accept" can never be read as a
    # token (real tokens are 43-char urlsafe strings anyway).
    path(
        "invitations/<str:token>",
        InvitationPreviewView.as_view(),
        name="workspace-invitation-preview",
    ),
    path(
        "invitations/<str:token>/decline",
        InvitationDeclineView.as_view(),
        name="workspace-invitation-decline",
    ),
    path(
        "invitations/<str:token>/claim",
        InvitationClaimView.as_view(),
        name="workspace-invitation-claim",
    ),
    # Internal API for service-to-service membership checks
    path(
        "internal/<uuid:workspace_id>/members/<uuid:user_id>",
        InternalMembershipView.as_view(),
        name="workspace-internal-membership",
    ),
    # Internal API: get-or-create personal workspace for a user
    path(
        "internal/users/<uuid:user_id>/personal",
        InternalPersonalWorkspaceView.as_view(),
        name="workspace-internal-personal",
    ),
    # Error-key registry for the stapel-translate collector (service/staff only).
    path("error-keys/", WorkspacesErrorKeysView.as_view(), name="error-keys"),
]


class GateEntry(NamedTuple):
    """One gated URL block: which flags gate which url patterns (capability-config.md §2 p.2).

    ``flags`` compose with OR — the block is mounted while ANY flag is on,
    and disappears only when ALL of them are off. Empty flags = always on.
    """
    name: str
    flags: tuple
    patterns: tuple


#: Gate registry (capability-config.md §2 p.2): workspaces has a settings
#: namespace (conf.py — role/capability registries and tuning knobs) but no
#: boolean feature gates — the whole URL surface is a single always-on
#: block. Declared as a registry entry (rather than left implicit) so the
#: capabilities.json emitter has a uniform mechanism across every module.
GATE_REGISTRY: dict = {
    'workspaces.api': GateEntry('workspaces.api', (), tuple(urlpatterns)),
}
