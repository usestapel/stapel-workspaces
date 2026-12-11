"""URL configuration for stapel-workspaces.

Composable per-block urlpatterns factories. Hosts either

    include('stapel_workspaces.urls')      # what the configuration enables

or assemble their own URLconf from the factories (mounted under their own
``v1/`` prefix)::

    from stapel_workspaces.urls import get_workspaces_urls, get_members_urls
    urlpatterns = [*get_workspaces_urls(), *get_members_urls()]

Each factory is gated by the ``WORKSPACES_*`` route axes of
``stapel_workspaces.conf`` (``enabled=None``, the default, consults them;
``enabled=True/False`` overrides them). A block whose axis is off is not
mounted: 404, and absent from the OpenAPI schema.
"""
from typing import NamedTuple

from django.urls import path

from .errors import WorkspacesErrorKeysView
from .views import (
    AccessView,
    WorkspacesCapabilitiesView,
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


class GateEntry(NamedTuple):
    """One gated URL block: which flags gate which url patterns.

    ``flags`` compose with OR — the block is mounted while ANY flag is on,
    and disappears only when ALL of them are off. Empty flags = always on.
    """
    name: str
    flags: tuple
    patterns: tuple


#: Gate registry (capability-config.md §2 p.2): every factory declares
#: ``(name, gating flags, patterns)`` through ``_gated()`` — the declaration
#: lives where the gating executes. Describes the full surface whatever is
#: mounted; the capabilities.json emitter (``stapel_workspaces._capabilities``)
#: reads it.
GATE_REGISTRY: dict = {}

#: ``{block: why-always-on}`` for the blocks with no flag.
_ALWAYS_ON = {
    'workspaces': "the workspace list, creation (WORKSPACE_CREATE_POLICY decides who), detail, roles, the instance shape and the preferred workspace: the module itself",
    'members': "the roster and its management: what a workspace is for",
    'audit': "the membership history of a workspace, readable by its members",
    'capabilities': "the frontend asks which surfaces exist before it renders any of them",
    'error_keys': "internal registry read by the translation collector; out of the product contract",
}

#: Gates of the blocks. ``GET capabilities`` reads these same tuples, so its
#: answer is what the URLconf mounts.
INVITATIONS_FLAGS = ('WORKSPACES_INVITATIONS',)
#: Phone invitations gate a FIELD of ``POST <ws>/members/invite`` (no route of
#: their own); the tuple feeds the access block and the capabilities answer.
PHONE_INVITATIONS_FLAGS = ('WORKSPACES_PHONE_INVITATIONS',)
MY_INVITATIONS_FLAGS = ('WORKSPACES_MY_INVITATIONS',)
JOIN_CODES_FLAGS = ('WORKSPACES_JOIN_CODES',)
PROVISIONING_FLAGS = ('WORKSPACES_PROVISIONING',)
INTERNAL_API_FLAGS = ('WORKSPACES_INTERNAL_API',)
#: ``me/access`` reports the standing those three features produce: mounted
#: while ANY of them is on (and it reports only the ones that are on).
ACCESS_STATE_FLAGS = PHONE_INVITATIONS_FLAGS + MY_INVITATIONS_FLAGS + JOIN_CODES_FLAGS


def _gated(name, enabled, flags, patterns):
    """Register a URL block and apply its gate in one step.

    Records the block in GATE_REGISTRY unconditionally, then hands the
    decision to ``stapel_core.django.surface.gated_urls`` (which records it
    in core's SURFACE_REGISTRY for the boot checks). ``enabled=None``
    consults the flags; ``True/False`` overrides them. A block with no flags
    is always on and carries its reason from ``_ALWAYS_ON``.
    """
    from stapel_core.django.surface import gated_urls

    from .conf import workspaces_settings

    GATE_REGISTRY[name] = GateEntry(name, tuple(flags), tuple(patterns))
    return gated_urls(
        f"workspaces.{name}", flags, patterns,
        settings=workspaces_settings, enabled=enabled,
        reason='' if flags else _ALWAYS_ON[name],
    )


def get_capabilities_urls(enabled=None):
    """``GET capabilities`` — which surfaces this deployment serves. Always on, public."""
    return _gated('capabilities', enabled, (), [
        path("capabilities", WorkspacesCapabilitiesView.as_view(), name="workspace-capabilities"),
    ])


def get_workspaces_urls(enabled=None):
    """Workspace list/create, roles, instance shape, preferred workspace, detail. Always on."""
    return _gated('workspaces', enabled, (), [
        path("", WorkspaceListCreateView.as_view(), name="workspace-list"),
        path("roles", RoleListView.as_view(), name="workspace-roles"),
        # Instance shape — public: read by someone who is no longer anyone to the workspace.
        path("instance", InstanceShapeView.as_view(), name="instance-shape"),
        path(
            "me/preferred-workspace",
            PreferredWorkspaceView.as_view(),
            name="workspace-preferred",
        ),
        path("<uuid:workspace_id>", WorkspaceDetailView.as_view(), name="workspace-detail"),
    ])


def get_members_urls(enabled=None):
    """The roster, member detail (role, removal) and the roster-side name edit;
    the membership history. Always on."""
    return _gated('members', enabled, (), [
        path(
            "<uuid:workspace_id>/members",
            MemberListView.as_view(),
            name="workspace-members",
        ),
        path(
            "<uuid:workspace_id>/members/<uuid:user_id>",
            MemberDetailView.as_view(),
            name="workspace-member-detail",
        ),
        # Roster-side name correction: an owner/admin fixes how a person is
        # shown. The target is a MEMBERSHIP of this workspace, never a bare
        # user id.
        path(
            "<uuid:workspace_id>/members/<uuid:user_id>/name",
            MemberNameView.as_view(),
            name="workspace-member-name",
        ),
    ]) + _gated('audit', enabled, (), [
        path(
            "<uuid:workspace_id>/audit",
            WorkspaceAuditView.as_view(),
            name="workspace-audit",
        ),
    ])


def get_invitations_urls(enabled=None):
    """Email invitations (``WORKSPACES_INVITATIONS``, on by default): invite,
    the admin invitation list and its actions, and the public token-addressed
    accept / preview / decline / claim. Phone invitations ride the invite
    route as a field (``WORKSPACES_PHONE_INVITATIONS``)."""
    return _gated('invitations', enabled, INVITATIONS_FLAGS, [
        path(
            "<uuid:workspace_id>/members/invite",
            MemberInviteView.as_view(),
            name="workspace-member-invite",
        ),
        # Admin-side invitation surface (#109): workspace-scoped and
        # capability-gated, distinct from the public token routes below.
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
    ])


def get_my_invitations_urls(enabled=None):
    """Invitations found by the caller's verified address
    (``WORKSPACES_MY_INVITATIONS``, off by default)."""
    return _gated('my_invitations', enabled, MY_INVITATIONS_FLAGS, [
        path("me/invitations", MyInvitationListView.as_view(), name="workspace-my-invitations"),
        path(
            "me/invitations/<uuid:invitation_id>/accept",
            MyInvitationAcceptView.as_view(),
            name="workspace-my-invitation-accept",
        ),
    ])


def get_access_urls(enabled=None):
    """``GET me/access`` — the caller's standing per workspace. Mounted while
    any of phone invitations, my invitations or join codes is on."""
    return _gated('access', enabled, ACCESS_STATE_FLAGS, [
        path("me/access", AccessView.as_view(), name="workspace-access"),
    ])


def get_join_codes_urls(enabled=None):
    """Join codes and join requests (``WORKSPACES_JOIN_CODES``, off by default)."""
    return _gated('join_codes', enabled, JOIN_CODES_FLAGS, [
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
    ])


def get_provisioning_urls(enabled=None):
    """Administrative account provisioning and password reset
    (``WORKSPACES_PROVISIONING``, on by default)."""
    return _gated('provisioning', enabled, PROVISIONING_FLAGS, [
        path(
            "<uuid:workspace_id>/members/provision",
            MemberProvisionView.as_view(),
            name="workspace-member-provision",
        ),
        # Nested under the member: the endpoint acts on a MEMBERSHIP, and
        # everything outside that set answers with one identical 404.
        path(
            "<uuid:workspace_id>/members/<uuid:user_id>/password/reset",
            MemberPasswordResetView.as_view(),
            name="workspace-member-password-reset",
        ),
    ])


def get_internal_urls(enabled=None):
    """Service-to-service membership check and personal-workspace get-or-create
    (``WORKSPACES_INTERNAL_API``, on by default). stapel-core's workspaces
    client and its preflight probe call them in a split deployment."""
    return _gated('internal_api', enabled, INTERNAL_API_FLAGS, [
        path(
            "internal/<uuid:workspace_id>/members/<uuid:user_id>",
            InternalMembershipView.as_view(),
            name="workspace-internal-membership",
        ),
        path(
            "internal/users/<uuid:user_id>/personal",
            InternalPersonalWorkspaceView.as_view(),
            name="workspace-internal-personal",
        ),
    ])


def get_error_keys_urls(enabled=None):
    """Error-key registry for the stapel-translate collector (service/staff only). Always on."""
    return _gated('error_keys', enabled, (), [
        path("error-keys/", WorkspacesErrorKeysView.as_view(), name="error-keys"),
    ])


urlpatterns = (
    get_capabilities_urls()
    + get_workspaces_urls()
    + get_access_urls()
    + get_my_invitations_urls()
    + get_join_codes_urls()
    + get_members_urls()
    + get_invitations_urls()
    + get_provisioning_urls()
    + get_internal_urls()
    + get_error_keys_urls()
)
