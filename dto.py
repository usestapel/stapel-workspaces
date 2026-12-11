"""Data Transfer Objects for workspaces API."""

from dataclasses import dataclass, field
from typing import Dict, List, Optional
from uuid import UUID


@dataclass
class MFAEnforcementStatus:
    """How far the workspace's require_mfa policy has actually got.

    Attributes:
        state: pending / enforcing / enforced / failed. Only "enforced" means every active member's second factor has been confirmed — a settings flag saying require_mfa=true says somebody asked for it, not that it holds. Example: enforcing
        attempts: How many sweeps have run since the policy was switched on. Example: 3
        checked_members: Members auth answered about in the last sweep. Example: 12
        noncompliant_members: Of those, members with no strong factor — suspended with reason no_mfa. Example: 2
        unverified_members: Active members whose factor nobody has confirmed yet. They are NOT admitted while the policy is on; this is the number an administrator has to get to zero. Example: 1
        last_attempt_at: ISO 8601 time of the last sweep; null before the first. Example: 2026-08-11T10:00:00Z
        completed_at: ISO 8601 time coverage last became complete; null while it is not. Example: null
        last_error: What auth answered when the last sweep failed, verbatim; empty otherwise. Never credential material. Example: FunctionCallError: mfa_status timed out
    """

    state: str
    attempts: int = 0
    checked_members: int = 0
    noncompliant_members: int = 0
    unverified_members: int = 0
    last_attempt_at: Optional[str] = None
    completed_at: Optional[str] = None
    last_error: str = ""


@dataclass
class WorkspaceResponse:
    """Workspace details.

    Attributes:
        id: Workspace UUID. Example: 0192f1a4-7c3e-7b2a-9d41-5e6f7a8b9c0d
        name: Display name. Example: Acme Engineering
        slug: URL-safe identifier. Example: acme-eng
        type: Workspace category. Example: work
        owner_id: Owner user UUID. Example: 0192a...
        owner_display_name: The owner's display name, best-effort from stapel-profiles (empty when it has none, is not installed, or is unreachable — never invented). Exists because a workspace NAME stopped identifying one: a person can belong to several spaces all called "Personal" — one per company that made them one — and ownership can be handed over, so "Personal" answers nothing on its own. Pickers draw it as the second line under the name. Resolved here rather than in each client, which would otherwise each need a profiles batch of its own for a caption. Example: Victor P.
        settings: Workspace settings JSON. Example: {}
        storage_used_bytes: Bytes currently stored. Example: 1048576
        storage_limit_bytes: Plan-determined cap. Example: 10737418240
        member_count: Number of members. Example: 3
        my_role: Role of the requesting user. Example: owner
        created_at: ISO 8601 creation time. Example: 2026-05-20T10:00:00Z
        updated_at: ISO 8601 last update time. Example: 2026-05-20T10:00:00Z
        my_capabilities: Granted capability strings of the requesting user's role, verbatim from the registry (wildcards like * included). Example: ["workspace.view", "members.view"]
        mfa_enforcement: State of the security.require_mfa policy — present on the single-workspace responses (GET/PATCH detail) when the policy is on, null otherwise. The settings block says what was asked for; this says what actually holds, so an administrator who switched MFA on is not told "done" while half the organization was never checked.
        can_delete: Whether THIS caller may delete THIS workspace right now. The ANSWER, not the inputs: a client deriving it from my_role alone draws a delete button on the instance's default workspace and on a personal workspace the next sign-in re-mints — both of which the endpoint refuses, which is the "button that leads to a refusal" defect. Same shape and same reason as can_create_workspace on the list response. Example: false
        delete_blocked_reason: The error code the DELETE would return, or "" when can_delete is true. The CODE rather than a sentence, so the client renders the refusal in the caller's own language through the error map it already ships. Server verdict and screen explanation are ONE evaluation (services.deletion_block_reason), so a screen cannot promise what the endpoint denies. Example: "error.409.workspace_is_instance_default"
        connectors_allowed: The workspace's settings.security.connectors_allowed switch, resolved (absent = true): whether requests a connected third-party application makes on a member's behalf count as that member here. A workspace with it off is still listed. Example: true
    """

    id: UUID
    name: str
    slug: str
    type: str
    owner_id: UUID
    settings: dict
    storage_used_bytes: int
    storage_limit_bytes: int
    member_count: int
    my_role: Optional[str]
    created_at: str
    updated_at: str
    my_capabilities: List[str] = field(default_factory=list)
    owner_display_name: str = ""
    mfa_enforcement: Optional[MFAEnforcementStatus] = None
    can_delete: bool = False
    delete_blocked_reason: str = ""
    connectors_allowed: bool = True


@dataclass
class WorkspaceListResponse:
    """The caller's own workspace list.

    Attributes:
        workspaces: The caller's active memberships (empty for a guest — see is_guest).
        is_guest: True when the caller holds NO active mandate anywhere (permissions.is_guest) — the wire form of the guest predicate, so a frontend can render the "incomplete dashboard" without re-deriving it from workspaces == []. Example: false
        default_workspace_id: Which workspace a client should open when the person has expressed no choice — the instance's STAPEL_WORKSPACES["DEFAULT_WORKSPACE_ID"], echoed back ONLY when the caller actually holds an active membership in it, else "". Clients read this instead of guessing: `workspaces[0]` of a list ordered by last access lands a person who belongs to several spaces wherever they happened to be last. A default, not a cage: an explicit choice (preferred_workspace_id) still wins. Example: "a8bba7ae-5d2e-43e5-9911-0553e7df50b3"
        preferred_workspace_id: The person's OWN stated choice of home workspace (PUT me/preferred-workspace), echoed back ONLY while the membership carrying it is active, else "". This is the "explicit choice" default_workspace_id documents itself as yielding to, so a client resolves preferred first and the instance default only after it. Never inferred from behaviour — where somebody last clicked is last_accessed_at, which is telemetry, not a choice. Example: "a8bba7ae-5d2e-43e5-9911-0553e7df50b3"
        can_create_workspace: Whether THIS caller may found a new workspace on this instance (WORKSPACE_CREATE_POLICY, evaluated by services.can_create_workspace). The ANSWER, not the policy name: resolving "instance_owner" client-side would mean re-implementing the instance-owner lookup in every client, and a client that got it wrong would draw a button that 403s — or hide one that should be there. Rides the list because the workspace switcher is the surface that draws "+ New space", and it already fetches this. Example: true
    """

    workspaces: List[WorkspaceResponse] = field(default_factory=list)
    is_guest: bool = False
    default_workspace_id: str = ""
    preferred_workspace_id: str = ""
    can_create_workspace: bool = False


@dataclass
class PreferredWorkspaceRequest:
    """Which workspace the person is choosing as home.

    Attributes:
        workspace_id: UUID of a workspace the caller actively belongs to. Example: a8bba7ae-5d2e-43e5-9911-0553e7df50b3
    """

    workspace_id: UUID


@dataclass
class PreferredWorkspaceResponse:
    """The caller's stated home workspace after the write.

    Attributes:
        preferred_workspace_id: The workspace now recorded as the caller's choice, or "" after a DELETE cleared it. Example: a8bba7ae-5d2e-43e5-9911-0553e7df50b3
    """

    preferred_workspace_id: str = ""


@dataclass
class WorkspaceCreateRequest:
    """Create-workspace payload.

    Attributes:
        name: Display name. Example: Acme Engineering
        slug: URL-safe identifier (auto-generated when omitted). Example: acme-eng
        type: personal or work. Example: work
    """

    name: str
    slug: Optional[str] = None
    type: str = "work"


@dataclass
class WorkspaceUpdateRequest:  # noqa: R004
    name: Optional[str] = None
    slug: Optional[str] = None
    settings: Optional[dict] = None


@dataclass
class MemberResponse:
    """Workspace member.

    Attributes:
        id: Membership UUID. Example: 0192f1a4-8d2e-7c1b-a3f5-6b7c8d9e0f1a
        workspace_id: Workspace UUID. Example: 0192f1a4-7c3e-7b2a-9d41-5e6f7a8b9c0d
        user_id: User UUID. Example: 3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d
        email: User email (best-effort, from JWT claim cache). Example: alice@example.com
        role: owner / admin / member / viewer. Example: admin
        invited_at: ISO 8601 invite timestamp. Example: 2026-05-20T10:00:00Z
        accepted_at: ISO 8601 acceptance timestamp; null while pending. Example: 2026-05-21T09:15:00Z
        last_accessed_at: ISO 8601 last access; null if never accessed. Example: 2026-05-22T08:00:00Z
        provisioned: Whether this is an org-created (synthetic) member joined via members/provision. Example: false
        suspended_at: ISO 8601 suspension timestamp; null while active. Suspension is not removal — the role stays but access is closed. Example: null
        suspension_reason: Why the membership is suspended (canonical value no_mfa); null while active.
        display_name: Best-effort display name — a live lookup in stapel-profiles when it is installed and has one, else the name typed at invite/provision time (never both, never invented when neither exists). Null when nobody has one yet. Example: Ada Lovelace
        mfa_compliant: Whether this member was PROVEN to hold a strong second factor — true, false, or null for "nobody has asked yet". Under a require_mfa policy the null is what an administrator acts on: those members are not admitted until the answer arrives. Example: true
        is_self: Whether this row IS the caller. Server-derived — the client is never asked to compare ids it may not have. Always false on the service-to-service membership read, where the caller is a service and not a member of anything. Example: false
    """

    id: UUID
    workspace_id: UUID
    user_id: UUID
    email: Optional[str]
    role: str
    invited_at: str
    accepted_at: Optional[str]
    last_accessed_at: Optional[str]
    provisioned: bool = False
    suspended_at: Optional[str] = None
    suspension_reason: Optional[str] = None
    display_name: Optional[str] = None
    mfa_compliant: Optional[bool] = None
    is_self: bool = False


@dataclass
class InternalMembershipResponse(MemberResponse):
    """Workspace member, as the service-to-service membership read reports it.

    The serializer reads a class's own docstring only, so the member fields
    are described again here (keep in step with MemberResponse).

    Attributes:
        id: Membership UUID. Example: 0192f1a4-8d2e-7c1b-a3f5-6b7c8d9e0f1a
        workspace_id: Workspace UUID. Example: 0192f1a4-7c3e-7b2a-9d41-5e6f7a8b9c0d
        user_id: User UUID. Example: 3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d
        email: User email (best-effort, from JWT claim cache). Example: alice@example.com
        role: owner / admin / member / viewer. Example: admin
        invited_at: ISO 8601 invite timestamp. Example: 2026-05-20T10:00:00Z
        accepted_at: ISO 8601 acceptance timestamp; null while pending. Example: 2026-05-21T09:15:00Z
        last_accessed_at: ISO 8601 last access; null if never accessed. Example: 2026-05-22T08:00:00Z
        provisioned: Whether this is an org-created (synthetic) member joined via members/provision. Example: false
        suspended_at: ISO 8601 suspension timestamp; null while active. Example: null
        suspension_reason: Why the membership is suspended (canonical value no_mfa); null while active.
        display_name: Best-effort display name (stapel-profiles, else the invite-time hint). Example: Ada Lovelace
        mfa_compliant: Whether this member was PROVEN to hold a strong second factor — true, false, or null for "nobody has asked yet". Example: true
        is_self: Always false here: the caller is a service, not a member. Example: false
        connectors_allowed: The workspace's settings.security.connectors_allowed switch (absent = true). Always present, also on the not-a-member 404 body: a consumer that reads false treats a request made on the member's behalf by a connected application as not a member, and treats an answer WITHOUT the field as no verdict. Example: true
    """

    connectors_allowed: bool = True

    @classmethod
    def of(cls, member: MemberResponse, *, connectors_allowed: bool) -> "InternalMembershipResponse":
        """The roster row *member*, plus the workspace's switch."""
        from dataclasses import fields as dataclass_fields

        return cls(
            **{f.name: getattr(member, f.name) for f in dataclass_fields(member)},
            connectors_allowed=connectors_allowed,
        )


@dataclass
class MemberInviteRequest:
    """Invite payload.

    Attributes:
        emails: Emails to invite (one invitation each). At least one email or phone is required across both lists. Example: ["alice@example.com"]
        role: Role to grant on acceptance. Example: member
        display_name: Name hint for the invitee (this invite's "Name" field), applied to every email in this request. Optional — an invite without one behaves exactly as before. NOT written into stapel-profiles directly (that store is the invitee's own): held on the invitation, copied onto the member at accept time, and shown only until stapel-profiles has a real name for the person. Example: Ada Lovelace
        phones: Phone numbers to invite in international format (one SMS invitation each, normalised to E.164); accepted by an account that verified that number. Example: ["+79991234567"]
        payload: Opaque host data stored on every invitation of this request and handed to the host's INVITATION_ACCEPT_HOOK on acceptance. A JSON object within PAYLOAD_MAX_BYTES; visible to workspace admins and to the invitee. Example: {"unit": "14"}
    """

    emails: List[str] = field(default_factory=list)
    role: str = "member"
    display_name: Optional[str] = None
    phones: List[str] = field(default_factory=list)
    payload: Optional[dict] = None


@dataclass
class MemberInviteResponse:  # noqa: R004
    invitations: List["InvitationResponse"] = field(default_factory=list)


@dataclass
class InvitationResponse:
    """One invitation row — the admin's "who has not accepted yet" table (#109).

    ``status`` is the derived label (``WorkspaceInvitation.status``), not a
    stored column: it is what the table renders and what the frontend
    routes the revoke/resend affordances on. The raw timestamps travel
    alongside it because "expires in 2 days" and "declined last Tuesday"
    are different rows on the same screen; the label alone cannot say
    when.

    The invite token is deliberately absent — it is a bearer secret that
    only ever leaves this service inside the invitation email.

    Attributes:
        id: Invitation UUID. Example: 0192f1a4-9e3f-7d2c-b4a6-7c8d9e0f1a2b
        workspace_id: Workspace UUID. Example: 0192f1a4-7c3e-7b2a-9d41-5e6f7a8b9c0d
        email: Invited email address (normalized lowercase); "" for a phone invitation. Example: alice@example.com
        role: Role granted on acceptance. Example: member
        status: Derived state. One of pending / accepted / declined / revoked / expired. Example: pending
        expires_at: ISO 8601 expiry time. Example: 2026-07-31T10:00:00Z
        accepted_at: ISO 8601 acceptance time; null unless accepted. Example: null
        declined_at: ISO 8601 decline time (the invitee said no); null unless declined. Example: null
        revoked_at: ISO 8601 revocation time (the workspace withdrew it); null unless revoked. Example: null
        created_at: ISO 8601 creation time. Example: 2026-07-24T10:00:00Z
        invited_by_id: UUID of the admin who sent it; null when that account is gone. Example: 0192a...
        display_name: Name hint typed for this invitee at invite time, if any; null otherwise. Example: Ada Lovelace
        revoked_by_id: UUID of the admin who withdrew it; null unless revoked, or when that account is gone. Example: 0192a...
        last_sent_at: ISO 8601 time the invitation letter (email) or SMS (phone) was last handed to the notification service; null if no hand-off succeeded. A hand-off is not a delivery receipt: whether the message went out is the notification service's to report. Example: 2026-07-24T10:00:00Z
        anchor: Which address the invitation is bound to: email / phone. Example: phone
        phone: Invited phone in E.164; null for an email invitation. Example: +79991234567
        payload: The host data attached at invite time (opaque to this module). Example: {"unit": "14"}
    """

    id: UUID
    workspace_id: UUID
    email: str
    role: str
    status: str
    expires_at: str
    accepted_at: Optional[str]
    declined_at: Optional[str]
    revoked_at: Optional[str]
    created_at: str
    invited_by_id: Optional[UUID] = None
    display_name: Optional[str] = None
    #: The actor behind ``revoked_at``. Paired with it deliberately: a
    #: screen that can say WHEN an invitation was withdrawn and not BY WHOM
    #: is the audit gap this field closes.
    revoked_by_id: Optional[UUID] = None
    #: When the invitee was last emailed about this invitation. The resend
    #: cooldown's clock, exposed so a client can disable its own resend
    #: affordance instead of discovering the 429 by pressing the button.
    last_sent_at: Optional[str] = None
    anchor: str = "email"
    phone: Optional[str] = None
    payload: dict = field(default_factory=dict)


@dataclass
class InvitationPreviewResponse:
    """Public (AllowAny) invitation preview — what the /invite/{token} page renders before any auth decision.

    Attributes:
        workspace_name: Display name of the inviting workspace. Example: Acme Engineering
        role: Role granted on acceptance. Example: member
        email_masked: Invited email, masked for the public page. Example: m***@e***.com
        status: Invitation state. One of pending / expired / revoked / accepted / declined. Example: pending
        email_registered: Whether an account already exists for the invited email — steers the frontend to login vs claim. Always false for a phone invitation (route on anchor instead). Example: false
        expires_at: ISO 8601 expiry time. Example: 2026-07-31T10:00:00Z
        anchor: Which address the invitation is bound to: email / phone. A phone invitation is taken up by signing in with that phone (OTP), then accepting; it has no claim step. Example: phone
        phone_masked: Invited phone, masked for the public page; "" for an email invitation. Example: +7*******67
        payload: The host data attached at invite time, for the page to render (opaque to this module). Example: {"unit": "14"}
    """

    workspace_name: str
    role: str
    email_masked: str
    status: str
    email_registered: bool
    expires_at: str
    anchor: str = "email"
    phone_masked: str = ""
    payload: dict = field(default_factory=dict)


@dataclass
class InvitationClaimResponse:
    """Login-grant mint for an unregistered invitee (claim step).

    Attributes:
        grant_token: Single-use, short-lived login grant token — exchange it at auth's POST /grant/exchange/ for a session (creates the verified account). A credential: never log it.
    """

    grant_token: str


@dataclass
class InvitationAcceptRequest:
    """Accept an invite.

    Attributes:
        token: Invite token from the email link.
    """

    token: str


@dataclass
class MemberUpdateRequest:  # noqa: R004
    role: str


@dataclass
class DisplayNameUpdateRequest:  # noqa: R004
    """Roster-side name correction (one field, both name-edit endpoints).

    Attributes:
        display_name: The name to show for this person. Held to stapel-profiles' display-name canon (validate_display_name) — this module never adds a second, differently-strict rule. Blank, whitespace-only, null and a missing key all mean the same thing: clear the name. Example: Ada Lovelace
    """

    display_name: Optional[str] = None


@dataclass
class DisplayNameResponse:
    """What the name is after the write — the stored value, not the request.

    Attributes:
        display_name: The stored name, trimmed and canon-checked. Empty string when the name was cleared. Example: Ada Lovelace
    """

    display_name: str


#: Allowed values of WorkspaceSecuritySettings.provisioned_user_policies —
#: mirrors auth's first_login_policies enum (spec §C2, #90). INDEPENDENT
#: checkboxes, not alternatives: an org may demand both.
PROVISIONED_USER_POLICIES = ("password_change", "mfa_enroll")

#: What an org gets when it has never touched the setting. Historical, and
#: deliberately non-empty: an org-provisioned account's password was chosen
#: by somebody other than its owner, so it must stop working at the first
#: login. See :attr:`WorkspaceSecuritySettings.policies_configured` for why
#: this default reaches provisioning but never invitation acceptance.
DEFAULT_PROVISIONED_USER_POLICIES = ("password_change",)


@dataclass
class WorkspaceSecuritySettings:
    """Typed shape of ``Workspace.settings["security"]`` (org-program spec §C3).

    Stored inside the free-form settings JSON (no schema migration); this
    dataclass is the canon of the known keys — extra keys in the block are
    preserved verbatim for client extension (the serializer seam validates
    only the known ones).

    Attributes:
        require_mfa: Whether membership requires a strong second factor. Turning it on sweeps current members via auth.mfa_status and suspends those without one (reason no_mfa); members losing their last strong factor later are suspended by the user.mfa_disabled consumer. Example: false
        provisioned_user_policies: First-login steps the org demands before an account it admits gets a session — INDEPENDENT checkboxes (#90), any subset of password_change / mfa_enroll. Applied to org-created accounts at provisioning and, when the org configured them explicitly, to invited accounts on acceptance. Example: ["password_change", "mfa_enroll"]
        policies_configured: Whether the org actually set the policies (as opposed to inheriting the default). Not a stored key — derived, and read-only on the wire. Example: false
        connectors_allowed: Whether requests made on a member's behalf by a connected third-party application count as that member here. Absent means true; false makes the internal membership and capability answers say so (connectors_allowed: false) for every member. Example: true
    """

    require_mfa: bool = False
    provisioned_user_policies: List[str] = field(
        default_factory=lambda: list(DEFAULT_PROVISIONED_USER_POLICIES)
    )
    policies_configured: bool = False
    connectors_allowed: bool = True

    @classmethod
    def from_settings(cls, settings: Optional[dict]) -> "WorkspaceSecuritySettings":
        """Parse the ``security`` block of a workspace settings dict.

        Absent/malformed values fall back to the safe defaults — the same
        "absence means defaults" contract as auth.verification.policy.

        Two spellings of the policies are read, newest first:
        ``provisioned_user_policies`` (a list, #90) and the pre-0.13
        ``provisioned_user_policy`` (a single string), so a workspace row
        written by an older release keeps its meaning without a data
        migration. Unknown members are dropped rather than failing the
        parse: this runs on every provisioning and every accept, and a
        typo in one JSON blob must not take an org's invitations down.
        """
        block = (settings or {}).get("security") or {}
        if not isinstance(block, dict):
            block = {}
        require_mfa = block.get("require_mfa", False)

        raw = block.get("provisioned_user_policies")
        if raw is None:
            legacy = block.get("provisioned_user_policy")
            raw = [legacy] if isinstance(legacy, str) else None
        configured = raw is not None
        if not isinstance(raw, (list, tuple)):
            raw = list(DEFAULT_PROVISIONED_USER_POLICIES)
        wanted = set(raw)
        policies = [p for p in PROVISIONED_USER_POLICIES if p in wanted]

        # Absent is true (every workspace written before the switch existed
        # keeps allowing); a stored value that is not a boolean can only come
        # from a write that bypassed validation and reads as false — a switch
        # nobody can read is not an allowance.
        connectors = block.get("connectors_allowed", True)

        return cls(
            require_mfa=bool(require_mfa) if isinstance(require_mfa, bool) else False,
            provisioned_user_policies=policies,
            policies_configured=configured,
            connectors_allowed=connectors if isinstance(connectors, bool) else False,
        )

    def policies_for_invited_members(self) -> List[str]:
        """Policies to impose on someone who joins by ACCEPTING an invitation.

        Empty unless the org configured the setting itself. The default
        (``password_change``) exists for accounts the org *created*, where
        somebody other than the owner picked the password and it has to
        stop working; imposing it on a person who joined with their own,
        pre-existing account would force a password rotation nobody asked
        for on every new hire of every org that never opened the security
        screen. A silent default may harden an account the org minted; it
        may not reach into an account the org merely invited.
        """
        return list(self.provisioned_user_policies) if self.policies_configured else []


@dataclass
class ProvisionMemberRequest:
    """Provision an org-created (synthetic) member (org-program spec §C1).

    Attributes:
        username_local: Local part of the login; the full username becomes "{workspace_slug}/{username_local}". Stock username alphabet, no slash. Example: jdoe
        password: Initial password chosen by the admin. Omitted: the server generates a crypto-strong one, returned once as generated_password. Example: null
        role: Role to grant (effective registry; owner is not provisionable). Example: member
        display_name: Display-name hint forwarded to auth/profiles. Example: Jane Doe
        email: Optional email anchor (stored UNVERIFIED by auth). When present, the provisioned-account email with the credentials is sent there. Normally omitted — synthetic accounts have no email. Example: null
    """

    username_local: str
    role: str = "member"
    password: Optional[str] = None
    display_name: Optional[str] = None
    email: Optional[str] = None


@dataclass
class ProvisionMemberResponse:
    """Result of provisioning an org member.

    Attributes:
        user_id: UUID of the created account. Example: 3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d
        username: Full namespaced login. Example: acme-eng/jdoe
        role: Granted role. Example: member
        generated_password: Server-generated initial password — returned exactly ONCE, only when the request omitted password. Store it or hand it to the user now; it cannot be re-fetched. A credential: never log it.
    """

    user_id: UUID
    username: str
    role: str
    generated_password: Optional[str] = None


@dataclass
class MemberPasswordResetRequest:
    """Reset a member's password on the organization's order (#110).

    Attributes:
        password: New password chosen by the admin. Omitted: the server generates a crypto-strong one, returned once as generated_password. Example: null
        reason: Free-text note recorded on auth's audit row (e.g. the ticket the request came in on). Example: SUP-42
    """

    password: Optional[str] = None
    reason: Optional[str] = None


@dataclass
class MemberPasswordResetResponse:
    """Result of an administrative password reset (#110).

    Attributes:
        user_id: UUID of the member whose password was reset. Example: 3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d
        generated_password: Server-generated password — returned exactly ONCE, only when the request omitted password. Hand it to the member out of band; it cannot be re-fetched. A credential: never log it. Example: null
        sessions_revoked: How many live sessions the reset ended. A reset that left them standing would not recover the account. Example: 2
        first_login_policies_applied: The steps now demanded of the member before their next session. Example: ["password_change"]
        notified: Whether the member was told their password was reset. False means the account has no contact channel — the admin is the only one who can tell them. Example: true
    """

    user_id: UUID
    sessions_revoked: int = 0
    generated_password: Optional[str] = None
    first_login_policies_applied: List[str] = field(default_factory=list)
    notified: bool = False


@dataclass
class RoleResponse:
    """One role of the effective registry (builtin + STAPEL_WORKSPACES overlay).

    Attributes:
        role: Role key. Example: admin
        rank: Ordering weight; higher = more powerful. Example: 300
        capabilities: Granted capability strings, verbatim (wildcards like * included). Example: ["workspace.view", "members.invite"]
        builtin: Whether the role key is one of the builtin four. Example: true
    """

    role: str
    rank: int
    capabilities: List[str]
    builtin: bool


@dataclass
class RoleListResponse:
    """The effective role registry (builtin four + STAPEL_WORKSPACES overlay).

    Attributes:
        roles: One entry per effective role, descending rank.
        capability_levels: Step-up level per namespaced capability string, builtin ``members.provision`` / ``members.password.reset`` / ``workspace.security.manage`` plus the deployment's ``STAPEL_WORKSPACES["CAPABILITY_LEVELS"]`` overlay. A capability absent from this map is ``"standard"`` — the client-side default. Lets a frontend stop hardcoding its own copy of this registry. Example: {"members.provision": "high"}
    """

    roles: List[RoleResponse] = field(default_factory=list)
    capability_levels: Dict[str, str] = field(default_factory=dict)


@dataclass
class InstanceShapeResponse:
    """How THIS instance is deployed — what the client needs to know before
    deciding what to show a person with no workspace.

    The ``landing`` axis (``STREET_LANDING_MODE``) has existed since
    2026-08-03 but lived only in backend config, with nothing exposing it —
    a client had no way to tell a closed deployment from a public cloud one.

    This matters because the screen shown to someone who is no longer (or
    never was) a workspace member differs by deployment:

    * ``none`` — closed deployment: the person has no workspace and none is
      obtainable. An honest screen says "you're not a member, ask for an
      invite" and offers no path forward;
    * ``personal`` — public cloud: they have their own workspace, and the
      client can route them there.

    Offering "create a workspace" to someone the instance will never let
    create one is a dead end drawn as a button.

    Attributes:
        landing: What a "street" (no-invite) arrival lands on. Example: personal
        registration_open: Whether self-registration is available. Example: true
    """

    landing: str
    registration_open: bool


@dataclass
class AuditEventResponse:
    """One line of a workspace's membership history.

    Attributes:
        id: Audit event UUID. Example: 0192f1a4-af40-7e3d-c5b7-8d9e0f1a2b3c
        action: What happened — a CLOSED vocabulary (models.AuditAction): invitation_created, invitation_accepted, invitation_revoked, invitation_declined, account_created_by_invitation, member_joined, member_provisioned, member_removed, member_role_changed, member_suspended, member_unsuspended. Example: member_removed
        actor_id: Who performed it; null for a transition nobody performed (a policy sweep). Example: 0192a...
        actor_display_name: Best-effort name of the actor, resolved like every other name in this module (stapel-profiles first); "" when unknown. Example: Ada Lovelace
        subject_id: Whom it happened to; null for an invitation to an address with no account yet. Example: 0192b...
        subject_display_name: Best-effort name of the subject; "" when unknown. Example: Alan Turing
        subject_email: The invited address, when the row is about an invitation. Example: new@acme.test
        role: Role involved, when the action carries one. Example: member
        metadata: Action-specific extras — old_role/new_role for a role change, reason for a suspension. Example: {"old_role": "member", "new_role": "admin"}
        created_at: ISO 8601 timestamp. Example: 2026-08-13T10:00:00Z
    """

    id: UUID
    action: str
    actor_id: Optional[UUID]
    actor_display_name: str
    subject_id: Optional[UUID]
    subject_display_name: str
    subject_email: str
    role: str
    metadata: dict
    created_at: str


@dataclass
class JoinCodeResponse:
    """The workspace's join code (admins only).

    Attributes:
        join_code: The current code, or null while joining by code is off. Example: K7M2QX9P
    """

    join_code: Optional[str] = None


@dataclass
class JoinCodeLookupResponse:
    """What a join code reveals before a request is filed — deliberately little.

    Attributes:
        workspace_id: UUID of the workspace the code belongs to. Example: 0192f1a4-7c3e-7b2a-9d41-5e6f7a8b9c0d
        workspace_name: Display name of the workspace. Example: Acme Engineering
        access: The caller's standing there: member / suspended / invited / pending / revoked / guest. Example: guest
    """

    workspace_id: UUID
    workspace_name: str
    access: str


@dataclass
class JoinRequestCreateRequest:
    """File a join request.

    Attributes:
        join_code: The code the workspace handed out (case and dashes ignored). Example: K7M2-QX9P
        payload: Opaque host data validated by the host's JOIN_REQUEST_VALIDATOR and handed to JOIN_REQUEST_APPROVE_HOOK on approval. A JSON object within PAYLOAD_MAX_BYTES. Example: {"unit": "14", "relation": "owner"}
    """

    join_code: str
    payload: Optional[dict] = None


@dataclass
class JoinRequestApproveRequest:
    """Approve a join request.

    Attributes:
        role: Role of the membership; omitted, JOIN_REQUEST_DEFAULT_ROLE. Example: member
    """

    role: Optional[str] = None


@dataclass
class JoinRequestDeclineRequest:
    """Decline a join request.

    Attributes:
        reason: Shown to the requester. Example: The unit number does not match our records
    """

    reason: str = ""


@dataclass
class JoinRequestResponse:
    """One join request.

    Attributes:
        id: Request UUID. Example: 0192f1a4-9e3f-7d2c-b4a6-7c8d9e0f1a2b
        workspace_id: Workspace UUID. Example: 0192f1a4-7c3e-7b2a-9d41-5e6f7a8b9c0d
        workspace_name: Workspace display name. Example: Acme Engineering
        user_id: Requester UUID. Example: 0192a3b4-1111-7d2c-b4a6-7c8d9e0f1a2b
        display_name: Requester's name (stapel-profiles), when known. Example: Ada Lovelace
        status: pending / approved / declined / cancelled. Example: pending
        payload: The host data stored with the request. Example: {"unit": "14"}
        role: Role the membership was created with; "" until approved. Example: member
        reason: The decliner's reason; "" otherwise. Example: ""
        decided_by_id: UUID of the admin who decided; null while pending or when withdrawn. Example: null
        decided_at: ISO 8601 decision (or withdrawal) time; null while pending. Example: null
        created_at: ISO 8601 submission time. Example: 2026-07-24T10:00:00Z
    """

    id: UUID
    workspace_id: UUID
    workspace_name: str
    user_id: UUID
    status: str
    payload: dict
    created_at: str
    display_name: Optional[str] = None
    role: str = ""
    reason: str = ""
    decided_by_id: Optional[UUID] = None
    decided_at: Optional[str] = None


@dataclass
class AccessStateResponse:
    """The caller's standing in one workspace.

    Attributes:
        workspace_id: Workspace UUID. Example: 0192f1a4-7c3e-7b2a-9d41-5e6f7a8b9c0d
        workspace_name: Workspace display name. Example: Acme Engineering
        state: member (active) / suspended (membership on hold) / invited (a live invitation names the caller) / pending (the caller's join request awaits a decision) / revoked (an admin removed the caller) / guest (none of these). Example: pending
        since: ISO 8601 time the state began; null for guest. Example: 2026-07-24T10:00:00Z
        invitation_id: The invitation an invited state rests on (accept it with POST me/invitations/{id}/accept). Example: null
        join_request_id: The request a pending state rests on. Example: 0192f1a4-9e3f-7d2c-b4a6-7c8d9e0f1a2b
    """

    workspace_id: UUID
    workspace_name: str
    state: str
    since: Optional[str] = None
    invitation_id: Optional[UUID] = None
    join_request_id: Optional[UUID] = None


@dataclass
class AccessResponse:
    """The caller's standing across workspaces (GET me/access).

    Attributes:
        is_guest: True when the caller holds no active membership anywhere. Example: true
        workspaces: One entry per workspace the caller has any standing in (all of them, or the one asked for with ?workspace_id=, which answers a guest entry when there is none).
    """

    is_guest: bool
    workspaces: List[AccessStateResponse] = field(default_factory=list)


@dataclass
class MyInvitationResponse:
    """A live invitation that names the caller (by email or verified phone).

    Attributes:
        id: Invitation UUID. Example: 0192f1a4-9e3f-7d2c-b4a6-7c8d9e0f1a2b
        workspace_id: Workspace UUID. Example: 0192f1a4-7c3e-7b2a-9d41-5e6f7a8b9c0d
        workspace_name: Workspace display name. Example: Acme Engineering
        role: Role granted on acceptance. Example: member
        anchor: email / phone. Example: phone
        payload: The host data attached at invite time. Example: {"unit": "14"}
        expires_at: ISO 8601 expiry time. Example: 2026-07-31T10:00:00Z
    """

    id: UUID
    workspace_id: UUID
    workspace_name: str
    role: str
    anchor: str
    expires_at: str
    payload: dict = field(default_factory=dict)


@dataclass
class InvitationSurfaceCapabilities:
    """Which invitation surfaces this deployment serves.

    Attributes:
        email: Invite, the admin invitation list and the token-addressed accept / preview / decline / claim are mounted (WORKSPACES_INVITATIONS). Example: true
        phone: POST {workspace_id}/members/invite takes phones (WORKSPACES_PHONE_INVITATIONS, with invitations on). Example: false
        mine: GET me/invitations and POST me/invitations/{id}/accept are mounted (WORKSPACES_MY_INVITATIONS). Example: false
    """

    email: bool
    phone: bool
    mine: bool


@dataclass
class WorkspacesCapabilitiesResponse:
    """Which workspace surfaces this deployment serves — read before rendering any of them.

    Every key is present whatever the configuration; a false key means the
    routes behind it are not mounted (404).

    Attributes:
        invitations: The invitation surfaces. Example: {"email": true, "phone": false, "mine": false}
        join_codes: Join codes and join requests are mounted (WORKSPACES_JOIN_CODES). Example: false
        access_state: GET me/access is mounted (any of phone invitations, my invitations, join codes). Example: false
        provisioning: POST {workspace_id}/members/provision and the administrative password reset are mounted (WORKSPACES_PROVISIONING). Example: true
        internal_api: The internal/ service-to-service routes are mounted (WORKSPACES_INTERNAL_API). Example: true
        create_policy: Who may create a workspace here: open / instance_owner / closed (the effective WORKSPACE_CREATE_POLICY). Example: open
    """

    invitations: InvitationSurfaceCapabilities
    join_codes: bool
    access_state: bool
    provisioning: bool
    internal_api: bool
    create_policy: str
