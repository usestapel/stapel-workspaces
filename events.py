"""Events published by stapel-workspaces.

Publishing goes through ``stapel_core.comm.emit`` (transactional outbox;
in-process in a monolith, bus in microservices) — see services.py. The
comm action name is ``workspace.personal.created``; its payload contract
lives in schemas/emits/workspace.personal.created.json.
"""
from dataclasses import dataclass
from typing import List

EVENT_WORKSPACE_PERSONAL_CREATED = "workspace.personal.created"
EVENT_WORKSPACE_MEMBER_REMOVED = "workspace.member_removed"
EVENT_WORKSPACE_MEMBER_ROLE_CHANGED = "workspace.member_role_changed"
EVENT_WORKSPACE_MEMBER_PROVISIONED = "workspace.member_provisioned"
EVENT_WORKSPACE_MEMBER_SUSPENDED = "workspace.member_suspended"
EVENT_WORKSPACE_MEMBER_UNSUSPENDED = "workspace.member_unsuspended"
EVENT_WORKSPACE_INVITATION_REVOKED = "workspace.invitation_revoked"
EVENT_WORKSPACE_MEMBER_PASSWORD_RESET = "workspace.member_password_reset"
EVENT_WORKSPACE_DELETED = "workspace.deleted"
EVENT_WORKSPACE_JOIN_REQUEST_SUBMITTED = "workspace.join_request_submitted"
EVENT_WORKSPACE_JOIN_REQUEST_APPROVED = "workspace.join_request_approved"
EVENT_WORKSPACE_JOIN_REQUEST_DECLINED = "workspace.join_request_declined"
EVENT_WORKSPACE_JOIN_REQUEST_CANCELLED = "workspace.join_request_cancelled"


@dataclass
class WorkspacePersonalCreatedPayload:
    """Payload for the workspace.personal.created event.

    Fields:
        user_id: UUID of the workspace owner.
        workspace_id: UUID of the created personal workspace.
    """

    user_id: str
    workspace_id: str


@dataclass
class WorkspaceMemberRemovedPayload:
    """Payload for the workspace.member_removed event.

    Business services subscribe to revoke live access (org-program spec §A4 —
    e.g. a rooms service disconnecting a kicked user from an ongoing call).

    Fields:
        workspace_id: UUID of the workspace.
        user_id: UUID of the removed member.
        role: Role the member held at removal.
        removed_by: UUID of the actor who removed them.
    """

    workspace_id: str
    user_id: str
    role: str
    removed_by: str


@dataclass
class WorkspaceMemberRoleChangedPayload:
    """Payload for the workspace.member_role_changed event.

    Fields:
        workspace_id: UUID of the workspace.
        user_id: UUID of the member.
        old_role: Previous role.
        new_role: New role.
        capabilities: Granted capability strings of the NEW role, verbatim
            (registry values; wildcards like "*" included).
    """

    workspace_id: str
    user_id: str
    old_role: str
    new_role: str
    capabilities: List[str]


@dataclass
class WorkspaceMemberProvisionedPayload:
    """Payload for the workspace.member_provisioned event.

    Emitted when an org-created (synthetic) account joins via
    POST members/provision (org-program spec §C1) — the audit/metering
    signal for the paid provisioning action. Never carries credential
    material (no password, generated or otherwise).

    Fields:
        workspace_id: UUID of the workspace.
        user_id: UUID of the provisioned user (created by auth.provision_user).
        role: Role granted to the new member.
        provisioned_by: UUID of the admin who performed the provisioning.
    """

    workspace_id: str
    user_id: str
    role: str
    provisioned_by: str


@dataclass
class WorkspaceMemberSuspendedPayload:
    """Payload for the workspace.member_suspended event.

    Suspension is not removal (org-program spec §C3): the membership row
    stays, but stops counting for every access check. Business services
    subscribe to revoke live access, exactly like member_removed.

    Fields:
        workspace_id: UUID of the workspace.
        user_id: UUID of the suspended member.
        role: Role the member holds (unchanged by suspension).
        reason: Suspension reason; canonical value "no_mfa" (require_mfa
            policy), vocabulary open for future reasons.
    """

    workspace_id: str
    user_id: str
    role: str
    reason: str


@dataclass
class WorkspaceMemberUnsuspendedPayload:
    """Payload for the workspace.member_unsuspended event.

    Fields:
        workspace_id: UUID of the workspace.
        user_id: UUID of the member whose suspension was lifted.
        role: Role the member holds.
        reason: The reason that was lifted (e.g. "no_mfa").
    """

    workspace_id: str
    user_id: str
    role: str
    reason: str


@dataclass
class WorkspaceInvitationRevokedPayload:
    """Payload for the workspace.invitation_revoked event (#109).

    The org withdrew a live invitation. Emitted through the transactional
    outbox in the same transaction as the ``revoked_at`` write, so it
    leaves iff the revocation commits — this is the audit answer to "who
    killed that invite", which the row itself cannot give (the model
    stores ``revoked_at`` but no ``revoked_by``).

    The invited **email is deliberately absent**: an invitation is
    addressed to a person who never consented to anything here, and an
    event fans out to every subscriber. The invitation UUID is enough for
    a subscriber that legitimately holds the row.

    Fields:
        workspace_id: UUID of the workspace.
        invitation_id: UUID of the revoked invitation.
        role: Role the invitation would have granted.
        revoked_by: UUID of the admin who withdrew it.
    """

    workspace_id: str
    invitation_id: str
    role: str
    revoked_by: str


@dataclass
class WorkspaceMemberPasswordResetPayload:
    """Payload for the workspace.member_password_reset event (#110).

    An organization administrator reset a member's password. Emitted
    through the transactional outbox — the org-side audit record of the
    action, which is what a workspace-scoped activity log reads; auth
    writes its own ``AuthAuditLog`` row for the same act with the same
    actor, and the two are meant to agree.

    **No credential material, ever.** Neither the new password nor
    anything derived from it appears here. The event fans out to every
    subscriber in the deployment; the generated password goes to exactly
    one place, the ordering admin's HTTP response, exactly once.

    Fields:
        workspace_id: UUID of the workspace.
        user_id: UUID of the member whose password was reset.
        role: Role the member holds (unchanged by the reset).
        reset_by: UUID of the admin who ordered it.
        sessions_revoked: How many live sessions the reset ended.
    """

    workspace_id: str
    user_id: str
    role: str
    reset_by: str
    sessions_revoked: int


@dataclass
class WorkspaceDeletedPayload:
    """Payload for the workspace.deleted event.

    A workspace reached its terminal state. Every module that scopes data by
    workspace id (recordings, docs, calendar, tasks) learns here, and decides
    for ITSELF whether that means purge, archive or ignore — this module
    announces, it does not reach into peer tables. A cascade would make
    deletion a distributed transaction and would put a recording's retention
    policy in the roster's hands, where it does not belong.

    **Ids and counts only, never emails.** The event fans out to every
    subscriber in the deployment — the same rule
    :class:`WorkspaceMemberPasswordResetPayload` states for itself.

    Fields:
        workspace_id: UUID of the deleted workspace.
        owner_id: UUID of the account that owned it.
        deleted_by: UUID of the actor who deleted it.
        type: Workspace category at deletion (personal / work).
        member_count: Active members it had when it ended — a subscriber
            sizing its own cleanup needs this, and cannot ask afterwards.
    """

    workspace_id: str
    owner_id: str
    deleted_by: str
    type: str
    member_count: int


@dataclass
class WorkspaceJoinRequestPayload:
    """Payload for ``workspace.join_request_submitted`` / ``_cancelled`` (0.41).

    Ids only: neither the host payload nor a decline reason travels — the
    event fans out to every subscriber, and a subscriber that needs them
    reads the request by id.

    Fields:
        workspace_id: UUID of the workspace.
        join_request_id: UUID of the request.
        user_id: UUID of the requester.
    """

    workspace_id: str
    join_request_id: str
    user_id: str


@dataclass
class WorkspaceJoinRequestDeclinedPayload:
    """Payload for ``workspace.join_request_declined`` (0.41).

    Fields:
        workspace_id: UUID of the workspace.
        join_request_id: UUID of the request.
        user_id: UUID of the requester.
        decided_by: UUID of the admin who declined.
    """

    workspace_id: str
    join_request_id: str
    user_id: str
    decided_by: str


@dataclass
class WorkspaceJoinRequestApprovedPayload:
    """Payload for ``workspace.join_request_approved`` (0.41).

    Fields:
        workspace_id: UUID of the workspace.
        join_request_id: UUID of the request.
        user_id: UUID of the requester, now a member.
        role: Role of the membership.
        decided_by: UUID of the admin who approved.
        member_created: False when the requester already held the
            membership (nothing joined; ``workspace.member_joined`` is not
            emitted then).
    """

    workspace_id: str
    join_request_id: str
    user_id: str
    role: str
    decided_by: str
    member_created: bool


EVENT_REGISTRY = {
    EVENT_WORKSPACE_PERSONAL_CREATED: WorkspacePersonalCreatedPayload,
    EVENT_WORKSPACE_DELETED: WorkspaceDeletedPayload,
    EVENT_WORKSPACE_MEMBER_REMOVED: WorkspaceMemberRemovedPayload,
    EVENT_WORKSPACE_MEMBER_ROLE_CHANGED: WorkspaceMemberRoleChangedPayload,
    EVENT_WORKSPACE_MEMBER_PROVISIONED: WorkspaceMemberProvisionedPayload,
    EVENT_WORKSPACE_MEMBER_SUSPENDED: WorkspaceMemberSuspendedPayload,
    EVENT_WORKSPACE_MEMBER_UNSUSPENDED: WorkspaceMemberUnsuspendedPayload,
    EVENT_WORKSPACE_INVITATION_REVOKED: WorkspaceInvitationRevokedPayload,
    EVENT_WORKSPACE_MEMBER_PASSWORD_RESET: WorkspaceMemberPasswordResetPayload,
    EVENT_WORKSPACE_JOIN_REQUEST_SUBMITTED: WorkspaceJoinRequestPayload,
    EVENT_WORKSPACE_JOIN_REQUEST_APPROVED: WorkspaceJoinRequestApprovedPayload,
    EVENT_WORKSPACE_JOIN_REQUEST_DECLINED: WorkspaceJoinRequestDeclinedPayload,
    EVENT_WORKSPACE_JOIN_REQUEST_CANCELLED: WorkspaceJoinRequestPayload,
}
