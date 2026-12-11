"""DRF views for the workspaces service.

Guest (anonymous session) stance
--------------------------------
With ``AUTH_ANONYMOUS`` on, a guest session is ``is_authenticated``, so a bare
``IsAuthenticated`` says nothing about whether guests belong on a view
(``stapel_core.adoption`` E001/W002). Every view here now states its answer,
and the shape of the answer follows from what this module is:

* **Everything scoped to a workspace is already closed to guests** — not by
  a permission class but by :func:`_capability_check` in the method body: a
  guest holds no ``WorkspaceMember`` row, so ``membership is None`` and the
  answer is 403 ``forbidden_workspace`` before any data is touched. The
  invitation views close the same way, by the email match (an anonymous
  account has no email; verifying one is exactly what flips
  ``is_anonymous`` off). Those views declare ``ANONYMOUS_DENIED`` — the
  declaration does not add the gate, it makes the existing gate readable
  from the class header instead of only from the method body.
* **``WorkspaceListCreateView`` is on the live guest path** and must stay
  open: an app header asks "which workspaces am I in?" for *every* session,
  guest included, to decide what to draw. For a guest the answer is an empty
  list — the truth, and cheaper than a 403 the header would have to special-
  case. Its POST half is a different question and is answered separately in
  the method (see there).
* **``RoleListView``** is deployment metadata (the role registry a
  ``RoleSelect`` renders), not anybody's data. Closing it would protect
  nothing and could only break a frontend.
"""

import copy
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import CharField, F, Q, Value
from django.db.models.functions import Coalesce, Concat, NullIf, Trim
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from stapel_core.comm.exceptions import (
    FunctionNotRegistered,
    FunctionRouteNotConfigured,
)
from stapel_core.core.language import parse_accept_language
from stapel_core.django.api.errors import (
    StapelErrorResponse,
    StapelResponse,
    error_403_forbidden,
)
from stapel_core.django.api.pagination import AnchorPagination
from stapel_core.django.api.permissions import (
    ANONYMOUS_ALLOWED,
    ANONYMOUS_DENIED,
    IsServiceRequest,
    IsStaffUser,
)
from stapel_core.django.api.views import SerializerSeamMixin
from stapel_core.django.jwt.delegation import is_read_only
from stapel_core.django.openapi.schemas import StapelErrorSerializer
from stapel_core.django.workspaces import invalidate_membership_cache
from stapel_core.signals import workspace_member_changed
from stapel_core.verification import requires_verification

from . import audit, entitlements, services
from .capabilities import (
    BUILTIN_ROLES,
    capabilities_for,
    effective_capability_levels,
    effective_roles,
    role_exceeds_rank,
    role_has_capability,
)
from .dto import (
    AccessResponse,
    AccessStateResponse,
    InternalMembershipResponse,
    JoinCodeLookupResponse,
    JoinCodeResponse,
    JoinRequestResponse,
    MyInvitationResponse,
    AuditEventResponse,
    DisplayNameResponse,
    MFAEnforcementStatus,
    InvitationClaimResponse,
    InvitationPreviewResponse,
    InvitationResponse,
    MemberInviteResponse,
    MemberPasswordResetResponse,
    MemberResponse,
    PreferredWorkspaceResponse,
    ProvisionMemberResponse,
    RoleListResponse,
    RoleResponse,
    WorkspaceListResponse,
    WorkspaceResponse,
)
from .errors import (
    ERR_400_ALREADY_MEMBER,
    ERR_400_PAYLOAD_TOO_LARGE,
    ERR_404_JOIN_CODE_NOT_FOUND,
    ERR_404_JOIN_REQUEST_NOT_FOUND,
    ERR_409_JOIN_REQUEST_NOT_PENDING,
    ERR_409_JOIN_REQUEST_PENDING,
    ERR_400_INVITATION_ALREADY_USED,
    ERR_400_INVITATION_DECLINED,
    ERR_400_INVITATION_EXPIRED,
    ERR_400_INVITATION_REVOKED,
    ERR_400_SLUG_TAKEN,
    ERR_402_ENTITLEMENT_REQUIRED,
    ERR_402_MEMBER_LIMIT_REACHED,
    ERR_403_FORBIDDEN_WORKSPACE,
    ERR_403_LAST_OWNER,
    ERR_403_MEMBERSHIP_SUSPENDED,
    ERR_403_MISSING_CAPABILITY,
    ERR_403_ROLE_EXCEEDS_INVITER_RANK,
    ERR_403_WORKSPACE_CREATION_CLOSED,
    ERR_404_INVITATION_NOT_FOUND,
    ERR_404_MEMBER_NOT_FOUND,
    ERR_404_WORKSPACE_NOT_FOUND,
    ERR_409_EMAIL_ALREADY_REGISTERED,
    ERR_409_INVITATION_REQUIRES_PHONE_SIGN_IN,
    ERR_429_INVITATION_GRANT_PENDING,
    ERR_429_INVITATION_RESEND_COOLDOWN,
    ERR_503_AUTH_UNAVAILABLE,
    ERR_503_BILLING_UNAVAILABLE,
)
from .models import (
    InvitationStatus,
    JoinRequest,
    JoinRequestStatus,
    Role,
    Workspace,
    WorkspaceInvitation,
    WorkspaceMember,
    WorkspaceType,
)
from .hooks import HookRefused, PayloadTooLarge
from .permissions import get_membership, is_guest, require_role, role_at_least
from .phones import mask_phone, verified_phone_of
from .serializers import (
    AccessResponseSerializer,
    InternalMembershipResponseSerializer,
    JoinCodeLookupResponseSerializer,
    JoinCodeResponseSerializer,
    JoinRequestApproveRequestSerializer,
    JoinRequestCreateRequestSerializer,
    JoinRequestDeclineRequestSerializer,
    JoinRequestResponseSerializer,
    MyInvitationResponseSerializer,
    AuditEventResponseSerializer,
    DisplayNameResponseSerializer,
    DisplayNameUpdateRequestSerializer,
    InstanceShapeResponseSerializer,
    WorkspacesCapabilitiesResponseSerializer,
    InternalPersonalWorkspaceResponseSerializer,
    InvitationAcceptRequestSerializer,
    InvitationClaimResponseSerializer,
    InvitationPreviewResponseSerializer,
    InvitationResponseSerializer,
    MemberInviteRequestSerializer,
    MemberInviteResponseSerializer,
    MemberPasswordResetRequestSerializer,
    MemberPasswordResetResponseSerializer,
    MemberResponseSerializer,
    MemberUpdateRequestSerializer,
    PreferredWorkspaceRequestSerializer,
    PreferredWorkspaceResponseSerializer,
    ProvisionMemberRequestSerializer,
    ProvisionMemberResponseSerializer,
    RoleListResponseSerializer,
    WorkspaceCreateRequestSerializer,
    WorkspaceListResponseSerializer,
    WorkspaceResponseSerializer,
    WorkspaceUpdateRequestSerializer,
)


#: The serializer seam is core's, not this module's. What stood here was a
#: byte-for-byte copy of ``stapel_core.django.api.views.SerializerSeamMixin``
#: — same two attributes, same two getters — which is exactly the duplication
#: core shipped the primitive to end. The alias keeps the local name that 19
#: view declarations and MODULE.md already use; it is the canonical class.
SerializerSeamsMixin = SerializerSeamMixin


class BillingSeamMixin:
    """Turns an unaskable plan ceiling into 503 for the whole view.

    Mixed in rather than written as an ``except`` at each call site because
    the seam is consulted from views AND from inside ``services`` under the
    workspace lock, and the set of call sites grows: a view that gains a
    method later inherits the mapping instead of re-deriving it. The 402
    denials stay per-call-site — those carry a limit the screen renders.
    """

    def handle_exception(self, exc):
        if isinstance(exc, entitlements.BillingUnavailable):
            return StapelErrorResponse(503, ERR_503_BILLING_UNAVAILABLE)
        return super().handle_exception(exc)


def _capability_check(membership, capability: str):
    """403 mapping for the capability layer (org-program spec §A2/§C3).

    Not a member at all → the historical ``forbidden_workspace`` boundary;
    a SUSPENDED member → ``membership_suspended`` with the reason as a
    param (callers fetch the membership with ``include_suspended=True`` so
    the honest state is reportable — a bare not-a-member 403 would hide
    the self-serve fix from the no_mfa case); a member whose role lacks
    the capability → ``missing_capability``.
    """
    if membership is None:
        return StapelErrorResponse(403, ERR_403_FORBIDDEN_WORKSPACE)
    if membership.suspended_at is not None:
        return StapelErrorResponse(
            403,
            ERR_403_MEMBERSHIP_SUSPENDED,
            params={"reason": membership.suspension_reason},
        )
    if not role_has_capability(membership.role, capability):
        return StapelErrorResponse(
            403, ERR_403_MISSING_CAPABILITY, params={"capability": capability}
        )
    return None


def _mandate_lost(lost: "services.ActorMandateLost"):
    """The door's 403, decided again under the workspace lock."""
    return StapelErrorResponse(403, lost.error_key, params=lost.params or None)


def _relock_mandate(workspace_id, actor, capability: str):
    """Lock the workspace and read *actor*'s mandate again (inside ``atomic``).

    For a write a view makes itself. Returns the refusal to answer, or None.
    """
    if services.lock_workspace(workspace_id) is None:
        return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
    try:
        services._reverify_actor(workspace_id, actor, capability)
    except services.ActorMandateLost as lost:
        return _mandate_lost(lost)
    return None


def _relock_mandate_over(workspace_id, actor, capability: str, target):
    """:func:`_relock_mandate` for a write on member *target*.

    Adds the owner-only gate and the rank ceiling over the target's
    current role, read under the same lock.
    """
    if services.lock_workspace(workspace_id) is None:
        return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
    try:
        row = WorkspaceMember.objects.select_for_update().filter(pk=target.pk).first()
        if row is None:
            return StapelErrorResponse(404, ERR_404_MEMBER_NOT_FOUND)
        mandate = services._reverify_actor(
            workspace_id, actor, capability, owner=row.role == Role.OWNER
        )
        services._reverify_rank(mandate, row.role)
    except services.ActorMandateLost as lost:
        return _mandate_lost(lost)
    return None


def _rank_check(actor_role: str, target_role: str):
    """403 when *target_role* outranks *actor_role* (rank-gard).

    Shared by invite/role-change/provision — every write that hands a role
    to somebody. Deliberately does not special-case ``owner``: the
    hardcoded owner-only gates at each call site already forbid granting or
    touching ``owner`` outright, and this ceiling gives the SAME verdict for
    it too (owner's rank always exceeds a non-owner actor's) — the two
    checks agree rather than one silently depending on the other never
    having been called for that case.
    """
    if role_exceeds_rank(target_role, actor_role):
        return StapelErrorResponse(
            403, ERR_403_ROLE_EXCEEDS_INVITER_RANK, params={"role": target_role}
        )
    return None


def _target_rank_check(workspace_id, actor_id, target_role: str):
    """403 when the member being ACTED ON outranks the actor.

    ``_rank_check`` caps the role handed out; this caps whom a write may
    touch. A capability (``members.role.change``/``remove``/``password.reset``,
    manage-people) says "may do this at all", not "to whom", so a custom
    role below admin that carries one could otherwise demote, remove or
    reset an admin. The hardcoded owner-only gates stay; this is the
    general ceiling under them.
    """
    actor = get_membership(workspace_id, actor_id)
    return _rank_check(actor.role, target_role) if actor else None


def _workspace_owner_names(workspaces) -> dict:
    """``{str(owner_id): display_name}`` for a batch of workspaces.

    One profiles call for the whole list, not one per row: the picker draws the
    owner under every workspace name, and a request per row is the N+1 the
    batch endpoint exists to prevent. Best-effort exactly like
    ``_member_display_names`` — an owner with no profile is simply absent, and
    the DTO carries "" rather than an id.
    """
    return services._fetch_profile_display_names(ws.owner_id for ws in workspaces)


def _mfa_enforcement_to_dto(ws: Workspace) -> MFAEnforcementStatus | None:
    """The workspace's MFA enforcement state, or None when the policy is off.

    The honest answer to "is MFA required here" (WORK-01): the settings
    block records the administrator's wish, this records what the sweep
    actually achieved — including the members nobody has been able to ask
    about, who are the ones an administrator has to act on.
    """
    if not services.security_settings_for(ws).require_mfa:
        return None
    record = services.mfa_enforcement_for(ws)
    return MFAEnforcementStatus(
        state=record.state,
        attempts=record.attempts,
        checked_members=record.checked_members,
        noncompliant_members=record.noncompliant_members,
        unverified_members=ws.members.active()
        .filter(mfa_compliant__isnull=True)
        .count(),
        last_attempt_at=(
            record.last_attempt_at.isoformat() if record.last_attempt_at else None
        ),
        completed_at=record.completed_at.isoformat() if record.completed_at else None,
        last_error=record.last_error,
    )


def _workspace_to_dto(
    ws: Workspace,
    my_role: str | None = None,
    member_count: int | None = None,
    owner_names: dict | None = None,
    mfa_enforcement: MFAEnforcementStatus | None = None,
) -> WorkspaceResponse:
    if member_count is None:
        # active(), not accepted(): a suspended membership counts for
        # nothing anywhere else — access, comm, the seat bill — and this
        # display counter was the last place still counting it (0.10.0).
        # An org showing "5 members" while its plan is billed for 4 is
        # exactly the drift the shared predicate exists to prevent.
        member_count = ws.members.active().count()
    if my_role and role_at_least(my_role, Role.OWNER):
        delete_blocked_reason = services.deletion_block_reason(ws)
    else:
        delete_blocked_reason = ERR_403_FORBIDDEN_WORKSPACE
    can_delete = not delete_blocked_reason
    return WorkspaceResponse(
        id=ws.id,
        name=ws.name,
        slug=ws.slug,
        type=ws.type,
        owner_id=ws.owner_id,
        settings=ws.settings or {},
        storage_used_bytes=ws.storage_used_bytes,
        storage_limit_bytes=ws.storage_limit_bytes,
        member_count=member_count,
        my_role=my_role,
        created_at=ws.created_at.isoformat(),
        updated_at=ws.updated_at.isoformat(),
        my_capabilities=capabilities_for(my_role) if my_role else [],
        # `owner_names` is the batched answer when a caller has one (the list
        # endpoint); a single-workspace response resolves it on its own rather
        # than returning "" — a field that is populated on the list and empty
        # on the detail of the same workspace is the kind of inconsistency
        # clients paper over with a cache lookup.
        owner_display_name=(
            owner_names
            if owner_names is not None
            else _workspace_owner_names([ws])
        ).get(str(ws.owner_id), ""),
        # Only the single-workspace responses carry it: the list endpoint
        # would pay a per-row count for a block nothing on a switcher reads.
        mfa_enforcement=mfa_enforcement,
        # The ANSWER for this caller, so a danger zone never draws a control
        # the endpoint would refuse. Authority first (only an owner deletes),
        # then the workspace's own two structural refusals — the same
        # `deletion_block_reason` the DELETE itself raises from, so the
        # advertised reason and the returned one cannot drift.
        can_delete=can_delete,
        delete_blocked_reason=delete_blocked_reason,
        connectors_allowed=services.connectors_allowed_for(ws),
    )


def _internal_member_to_dto(member: WorkspaceMember) -> InternalMembershipResponse:
    """A member as the service-to-service read reports it: the roster row
    plus the workspace's connectors switch."""
    dto = _member_to_dto(
        member, _member_display_names([member]).get(str(member.user_id)),
        # Service-to-service read: the caller is another service, not a
        # person, so there is no viewer for this row to be. `None` is the
        # honest answer, and it is stated rather than defaulted.
        viewer_id=None,
    )
    return InternalMembershipResponse.of(
        dto, connectors_allowed=services.connectors_allowed_for(member.workspace)
    )


def _member_to_dto(
    m: WorkspaceMember,
    display_name: str | None = None,
    *,
    viewer_id,
) -> MemberResponse:
    """Present a member to a specific viewer.

    ``viewer_id`` is keyword-only and has NO default on purpose. ``is_self`` is
    the one field here the server must answer and the client cannot: a roster
    row carries ``user_id``, but a frontend comparing it against whatever it
    believes its own id to be is inferring identity from data it was handed,
    which is precisely what "the server knows the viewer" exists to replace.
    A default would let a new call site silently answer "not you" for the
    viewer's own row — the exact bug this field was added to end — so every
    call site is made to say who is looking, including the one whose honest
    answer is ``None``.
    """
    return MemberResponse(
        id=m.id,
        workspace_id=m.workspace_id,
        user_id=m.user_id,
        email=getattr(m.user, "email", None),
        role=m.role,
        invited_at=m.invited_at.isoformat(),
        accepted_at=m.accepted_at.isoformat() if m.accepted_at else None,
        last_accessed_at=m.last_accessed_at.isoformat() if m.last_accessed_at else None,
        provisioned=m.provisioned,
        suspended_at=m.suspended_at.isoformat() if m.suspended_at else None,
        suspension_reason=m.suspension_reason or None,
        display_name=display_name,
        mfa_compliant=m.mfa_compliant,
        # Compared as strings: user_id is a UUID column while a viewer id
        # arrives from request.user.id (UUID) or a JWT claim (str), and
        # UUID("...") != "..." is silently False.
        is_self=viewer_id is not None and str(m.user_id) == str(viewer_id),
    )


def _member_display_names(members) -> dict:
    """Resolve display names for a batch of members (stapel-profiles first).

    stapel-profiles wins whenever it has a name (a live, canonical answer);
    ``display_name_hint`` — the name typed at invite/provision time — is the
    fallback for exactly the gap that leaves open: profiles not installed in
    this deployment, unreachable, or simply not having caught up yet. Never
    both, never invented when neither exists.
    """
    members = list(members)
    names = services._fetch_profile_display_names(m.user_id for m in members)
    for m in members:
        key = str(m.user_id)
        if not names.get(key) and m.display_name_hint:
            names[key] = m.display_name_hint
    return names


def _member_display_name_expr():
    """SQL expression for a member's display name.

    Mirrors how the member surface already *presents* a member — ``_member_to_dto``
    joins ``user`` and surfaces its identity — but resolves the name the way a
    people-picker shows it: prefer the user's full name, fall back to username,
    then email. Used for BOTH ``?search=`` matching and the stable ordering so
    every downstream multi-tenant project stops hand-rolling its own member
    listing (BACKLOG G12).
    """
    full_name = Trim(
        Concat(
            Coalesce(F("user__first_name"), Value("")),
            Value(" "),
            Coalesce(F("user__last_name"), Value("")),
        )
    )
    return Coalesce(
        NullIf(full_name, Value("")),
        F("user__username"),
        F("user__email"),
        Value(""),
        output_field=CharField(),
    )


def _invitation_state_error(inv: WorkspaceInvitation):
    """Shared 400 mapping for acting on a non-pending invitation.

    Used by accept, decline and claim so all three agree on the state
    machine and its precedence (revoked > accepted > declined > expired —
    the same order ``WorkspaceInvitation.status`` derives its label in).
    Returns ``None`` while the invitation is actionable (pending).
    """
    if inv.revoked_at:
        return StapelErrorResponse(400, ERR_400_INVITATION_REVOKED)
    if inv.accepted_at:
        return StapelErrorResponse(400, ERR_400_INVITATION_ALREADY_USED)
    if inv.declined_at:
        return StapelErrorResponse(400, ERR_400_INVITATION_DECLINED)
    if inv.expires_at and inv.expires_at < timezone.now():
        return StapelErrorResponse(400, ERR_400_INVITATION_EXPIRED)
    return None


def _mask_email(email: str) -> str:
    """Mask an email for the public invitation preview: ``m***@e***.com``.

    First character of the local part and of the domain name survive, the
    TLD stays readable — enough for the invitee to recognize their own
    address, useless for harvesting.
    """
    local, _, domain = email.partition("@")
    domain_name, dot, tld = domain.rpartition(".")
    masked_local = f"{local[:1] or '*'}***"
    if dot:
        return f"{masked_local}@{domain_name[:1] or '*'}***.{tld}"
    return f"{masked_local}@{domain[:1] or '*'}***"


def _email_registered(email: str) -> bool:
    """Whether an account already exists for the invited email (spec §B2)."""
    return get_user_model().objects.filter(email__iexact=email).exists()


class TokenPathNoLogMixin:
    """Keep the invite token out of the logs (org-program spec §B2).

    The invite-flow endpoints carry the bearer token in the URL path, and
    Django's request logging writes ``request.path`` for every 4xx/5xx
    response (``django.core.handlers.base`` → ``log_response``) — which
    would persist the secret in plaintext logs on any miss (404 probe,
    expired token, throttle 429...). ``log_response`` honours the
    documented ``_has_been_logged`` flag on the response; setting it here
    suppresses exactly that path log for these views. Runs in
    ``finalize_response`` so DRF-handled exceptions (401/403/429) are
    covered too. Module code never logs the token either.
    """

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        if response.status_code >= 400:
            response._has_been_logged = True
        return response


class InvitationThrottle(ScopedRateThrottle):
    """Enumeration backstop for the AllowAny invitation endpoints.

    The invite token is a bearer secret, but a public endpoint still must
    not be free to enumerate. DRF resolves scoped rates from the global
    ``DEFAULT_THROTTLE_RATES`` setting, which a library module cannot own —
    the rate is read from the module namespace instead
    (``STAPEL_WORKSPACES["INVITATION_THROTTLE"]``; the stapel-geo
    ``GeocodingThrottle`` canon). ``None`` disables throttling.
    """

    scope = "workspace-invitation"

    def get_rate(self):
        from .conf import workspaces_settings

        return workspaces_settings.INVITATION_THROTTLE


def _invitation_to_dto(inv: WorkspaceInvitation) -> InvitationResponse:
    return InvitationResponse(
        id=inv.id,
        workspace_id=inv.workspace_id,
        email=inv.email,
        role=inv.role,
        status=str(inv.status),
        expires_at=inv.expires_at.isoformat(),
        accepted_at=inv.accepted_at.isoformat() if inv.accepted_at else None,
        declined_at=inv.declined_at.isoformat() if inv.declined_at else None,
        revoked_at=inv.revoked_at.isoformat() if inv.revoked_at else None,
        created_at=inv.created_at.isoformat(),
        invited_by_id=inv.invited_by_id,
        display_name=inv.display_name_hint or None,
        revoked_by_id=inv.revoked_by_id,
        last_sent_at=inv.last_sent_at.isoformat() if inv.last_sent_at else None,
        anchor=inv.anchor,
        phone=inv.phone or None,
        payload=inv.payload or {},
    )


def _resend_cooldown_response(retry_after: int):
    """429 for a resend inside the cooldown window.

    ``retry_after`` travels twice on purpose: as an error param (so the
    localized sentence can name the wait, and a client can count down) and
    as the standard ``Retry-After`` header, which is what generic HTTP
    clients, proxies and retry middleware already know how to read.
    """
    resp = StapelErrorResponse(
        429,
        ERR_429_INVITATION_RESEND_COOLDOWN,
        params={"retry_after": retry_after},
    )
    resp["Retry-After"] = str(retry_after)
    return resp


def _invitation_terminal_error(inv: WorkspaceInvitation):
    """State mapping for acting on an invitation the TTL may have caught.

    :func:`_invitation_state_error` minus the expiry clause. Used by resend,
    which exists precisely to revive an expired invitation: an expired row
    is a *delivery* failure, and the three stored timestamps are
    *decisions*. Returns ``None`` while the invitation is still unresolved
    — the same set ``InvitationQuerySet.unresolved()`` selects, so the
    view's answer and the service's compare-and-set agree on the boundary
    by construction.
    """
    if inv.revoked_at:
        return StapelErrorResponse(400, ERR_400_INVITATION_REVOKED)
    if inv.accepted_at:
        return StapelErrorResponse(400, ERR_400_INVITATION_ALREADY_USED)
    if inv.declined_at:
        return StapelErrorResponse(400, ERR_400_INVITATION_DECLINED)
    return None


def _ensure_landing_before_list(request) -> None:
    """Apply the street landing policy before a fresh account's first list.

    Only with ``ENSURE_LANDING_ON_LIST`` on, and only for an account that
    has no membership row at all (active, invited or suspended): such an
    account is one the ``user.registered`` subscriber has not reached yet.
    Without this, a client that reads the list right after signup gets an
    empty list and concludes the account has no workspace.

    Never under a delegated token: it speaks for the user read-only, so the
    read must not create anything on their behalf. The token decides, not a
    request parameter.
    """
    from .conf import ensure_landing_on_list

    if not ensure_landing_on_list():
        return
    if is_read_only(request):
        return
    user = request.user
    if WorkspaceMember.objects.filter(user=user).exists():
        return
    services.resolve_landing_workspace(user, origin="street")


@extend_schema(tags=["Workspaces"])
class WorkspaceListCreateView(BillingSeamMixin, SerializerSeamsMixin, APIView):
    permission_classes = [permissions.IsAuthenticated]
    # GET is a live guest path: an app header asks "which workspaces am I in?"
    # for every session, guest included, to decide what to draw (a client
    # navbar does exactly this). The answer for a guest is an empty list — its
    # own memberships, of which it has none. POST is a separate question and
    # is answered inside `post` itself; see the guard there.
    stapel_anonymous_access = ANONYMOUS_ALLOWED
    request_serializer_class = WorkspaceCreateRequestSerializer
    response_serializer_class = WorkspaceResponseSerializer
    list_response_serializer_class = WorkspaceListResponseSerializer

    def get_list_response_serializer_class(self):
        return self.list_response_serializer_class

    @extend_schema(responses={200: WorkspaceListResponseSerializer})
    def get(self, request):  # noqa: R007
        _ensure_landing_before_list(request)
        # Suspended memberships are excluded: suspension closes access to
        # the org entirely (spec §C3) — the workspace disappears from the
        # member's own list until the suspension lifts.
        live = services.user_workspace_memberships(request.user.pk)
        # ONE profiles call for every owner in the list — see
        # `_workspace_owner_names`.
        owner_names = _workspace_owner_names(m.workspace for m in live)
        workspaces = [
            _workspace_to_dto(m.workspace, my_role=m.role, owner_names=owner_names)
            for m in live
        ]
        # Definitionally the same answer as permissions.is_guest(request.user)
        # (same active()+deleted_at__isnull filter this loop already applied)
        # — read off the list already fetched instead of a second query.
        # test_guest_predicate.py pins the two never drifting apart.
        #
        # The instance default is echoed back ONLY when this caller is
        # actually a member of it. A client told to open a workspace it
        # cannot open would trade one wrong screen for another — and the
        # membership list needed to decide that is right here, already
        # fetched.
        from .conf import workspaces_settings

        configured = str(workspaces_settings.DEFAULT_WORKSPACE_ID or "")
        # str() on both sides deliberately: `w.id` is a UUID and the setting
        # is a string, and `UUID(...) == "a8bb..."` is False in Python — the
        # comparison would have silently never matched, which is the same
        # shape of defect this whole key exists to remove.
        default_id = (
            configured
            if configured and any(str(w.id) == configured for w in workspaces)
            else ""
        )
        # The person's own stated choice, echoed on the same response the
        # client already fetches — no second round trip to learn where home
        # is, and no window in which the list has arrived but the choice has
        # not. Guarded by the same rule as the instance default: active
        # membership or "".
        preferred_id = (
            services.preferred_workspace_id_for(request.user)
            if workspaces
            else ""
        )
        return StapelResponse(
            self.get_list_response_serializer_class()(
                WorkspaceListResponse(
                    workspaces=workspaces,
                    is_guest=not workspaces,
                    default_workspace_id=default_id,
                    preferred_workspace_id=preferred_id,
                    # The instance's creation policy, ANSWERED FOR THIS
                    # CALLER — not the policy name, which would put the
                    # instance-owner lookup back on the client. It rides the
                    # list because the switcher is the surface that draws the
                    # "+ New space" control, and it already fetches this.
                    can_create_workspace=services.can_create_workspace(request.user),
                )
            )
        )

    @extend_schema(
        request=WorkspaceCreateRequestSerializer,
        responses={201: WorkspaceResponseSerializer},
    )
    def post(self, request):  # noqa: R007
        # The other half of this view's guest stance. Listing is open to a
        # guest (see the class header); creating is not. A workspace has an
        # owner, and `create_workspace` makes the caller it — for an ORG that
        # owner is also the billing anchor. An anonymous account is throwaway
        # by construction: nobody can ever log back into it, so the org would
        # outlive the only account that can administer or pay for it. The
        # entitlement seam below cannot catch this, because it degrades to
        # allow when billing is not installed, and a PERSONAL workspace is
        # never gated by it at all.
        if getattr(request.user, "is_anonymous", False):
            return error_403_forbidden()
        # WHO MAY FOUND A WORKSPACE ON THIS INSTANCE (WORKSPACE_CREATE_POLICY).
        # A public cloud answers "anyone"; a private one answers "the owner of
        # the cloud" — on an instance where entry is by invitation, a member
        # who could mint their own org would step outside the org they were
        # invited into. Evaluated by the same helper the `can_create_workspace`
        # flag on the LIST response is drawn from, so the button a client shows
        # and the door it opens can never disagree.
        if not services.can_create_workspace(request.user):
            return StapelErrorResponse(403, ERR_403_WORKSPACE_CREATION_CLOSED)
        ser = self.get_request_serializer_class()(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        slug = getattr(data, "slug", None)
        if slug and Workspace.objects.filter(slug=slug).exists():
            return StapelErrorResponse(400, ERR_400_SLUG_TAKEN)
        # Entitlement seam (spec §D2): creating an ORGANIZATION (type=work)
        # is plan-gated on the creator — the would-be owner and billing
        # anchor. Personal workspaces are never gated. The seam fails
        # closed: an unreachable billing raises BillingUnavailable (503
        # via the mixin), it does not hand out an unlimited plan.
        if (data.type or WorkspaceType.WORK) == WorkspaceType.WORK:
            verdict = entitlements.check_entitlement(
                request.user.pk, entitlements.ENT_ORG
            )
            if not verdict.allowed:
                return StapelErrorResponse(402, ERR_402_ENTITLEMENT_REQUIRED)
        ws = services.create_workspace(
            user=request.user,
            name=data.name,
            slug=slug,
            type=data.type or "work",
        )
        return StapelResponse(
            self.get_response_serializer_class()(
                _workspace_to_dto(ws, my_role=Role.OWNER)
            ),
            status=status.HTTP_201_CREATED,
        )


@extend_schema(tags=["Workspaces"])
class PreferredWorkspaceView(SerializerSeamsMixin, APIView):
    """``PUT/DELETE me/preferred-workspace`` — the person states where home is.

    ``STAPEL_WORKSPACES["DEFAULT_WORKSPACE_ID"]`` already describes itself as
    "a DEFAULT, not a cage: a person still switches spaces, and their
    explicit choice wins over it"; this endpoint is where that choice is
    written down, so a client never has to guess it from a recency-ordered
    list.

    The choice is stated, never inferred. ``last_accessed_at`` remains what
    it has always been: telemetry written as a side effect of a GET, used to
    sort the list and for nothing else.

    Deliberately user-scoped rather than workspace-scoped
    (``.../<workspace_id>/prefer``): there is exactly one answer per person,
    and a route shaped per workspace would invite a second one.
    """

    permission_classes = [permissions.IsAuthenticated]
    # A guest holds no WorkspaceMember row anywhere, so the active-membership
    # lookup below finds nothing and answers the same 404 as any other
    # non-member — before a row of anybody's is written. The declaration does
    # not add the gate; it makes it readable from the class header.
    stapel_anonymous_access = ANONYMOUS_DENIED
    request_serializer_class = PreferredWorkspaceRequestSerializer
    response_serializer_class = PreferredWorkspaceResponseSerializer

    @extend_schema(
        request=PreferredWorkspaceRequestSerializer,
        responses={200: PreferredWorkspaceResponseSerializer},
    )
    def put(self, request):  # noqa: R007
        ser = self.get_request_serializer_class()(data=request.data)
        ser.is_valid(raise_exception=True)
        try:
            member = services.set_preferred_workspace(
                user=request.user, workspace_id=ser.validated_data.workspace_id
            )
        except WorkspaceMember.DoesNotExist:
            # One identical answer for "does not exist", "you are not in it",
            # "your invitation is still pending" and "you are suspended".
            # Distinguishing them would let anyone probe the instance for
            # which workspace ids are real.
            return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        return StapelResponse(
            self.get_response_serializer_class()(
                PreferredWorkspaceResponse(
                    preferred_workspace_id=str(member.workspace_id)
                )
            )
        )

    @extend_schema(responses={200: PreferredWorkspaceResponseSerializer})
    def delete(self, request):  # noqa: R007
        """Clear the choice — back to the instance default / the client's chain.

        Answers 200 with an empty id rather than 204: the client's whole job
        here is to re-resolve, and handing it the new state saves it from
        guessing what "no content" left behind. Idempotent.
        """
        services.set_preferred_workspace(user=request.user, workspace_id=None)
        return StapelResponse(
            self.get_response_serializer_class()(PreferredWorkspaceResponse())
        )


@extend_schema(tags=["Workspaces"])
class WorkspaceDetailView(SerializerSeamsMixin, APIView):
    permission_classes = [permissions.IsAuthenticated]
    # Gated in the body by `_resolve` → `_capability_check` (workspace.view /
    # workspace.update / workspace.delete). A guest holds no membership row,
    # so `membership is None` → 403 forbidden_workspace. Declared rather than
    # enforced by a permission class so the answer stays the keyed 403 the
    # frontend routes on, instead of an anonymous permission refusal.
    stapel_anonymous_access = ANONYMOUS_DENIED
    request_serializer_class = WorkspaceUpdateRequestSerializer
    response_serializer_class = WorkspaceResponseSerializer

    def _resolve(self, request, workspace_id, capability: str = "workspace.view"):
        ws = Workspace.objects.filter(id=workspace_id, deleted_at__isnull=True).first()
        if not ws:
            return None, None, StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        membership = get_membership(ws.id, request.user.id, include_suspended=True)
        err = _capability_check(membership, capability)
        if err:
            return None, None, err
        return ws, membership, None

    @extend_schema(responses={200: WorkspaceResponseSerializer})
    def get(self, request, workspace_id):  # noqa: R007
        ws, membership, err = self._resolve(request, workspace_id)
        if err:
            return err
        # Recency telemetry is a write; a delegated (read-only) token skips it.
        if not is_read_only(request):
            membership.last_accessed_at = timezone.now()
            membership.save(update_fields=["last_accessed_at"])
        return StapelResponse(
            self.get_response_serializer_class()(
                _workspace_to_dto(
                    ws,
                    my_role=membership.role,
                    mfa_enforcement=_mfa_enforcement_to_dto(ws),
                )
            )
        )

    @extend_schema(
        request=WorkspaceUpdateRequestSerializer,
        responses={200: WorkspaceResponseSerializer},
    )
    def patch(self, request, workspace_id):  # noqa: R007
        ws, membership, err = self._resolve(request, workspace_id, "workspace.update")
        if err:
            return err
        ser = self.get_request_serializer_class()(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        patch = getattr(data, "settings", None)
        settings = (
            services.merge_settings_patch(ws.settings, patch)
            if patch is not None else None
        )
        # Any PATCH whose RESULT changes the `security` block is the HIGH
        # surface of this endpoint (spec §C3): extra capability gate
        # (workspace.security.manage) + step-up on the delegate method. The
        # outcome is compared, not the payload, so removing the block (a
        # null) is guarded too; ordinary PATCHes stay step-up-free.
        if settings is not None and settings.get("security") != (
            ws.settings or {}
        ).get("security"):
            err = _capability_check(membership, "workspace.security.manage")
            if err:
                return err
            return self._patch_security(request, ws, membership, data, settings)
        err, locked, _security = self._apply_patch(ws, data, actor=request.user)
        if err:
            return err
        return StapelResponse(
            self.get_response_serializer_class()(
                _workspace_to_dto(locked, my_role=membership.role)
            )
        )

    @requires_verification(scope="sensitive")
    def _patch_security(self, request, ws, membership, data, settings):
        """Step-up-guarded branch: the PATCH touches the security block.

        Flipping ``require_mfa`` ON runs the sweep (``auth.mfa_status`` per
        member; no strong factor → suspension with reason ``no_mfa``) and
        answers with what the sweep ACHIEVED, in ``mfa_enforcement``: a
        member auth could not be asked about leaves the workspace
        ``enforcing``/``failed``, not ``enforced``, and stays out at the
        door (``permissions.get_membership``) until somebody gets an
        answer. Reporting a 200 as "MFA is now required" while half the
        organization had never been checked is WORK-01, and the response
        body is where it was invisible. Flipping the policy OFF lifts the
        ``no_mfa`` suspensions it caused and forgets the stored answers.
        """
        err, locked, (was_require_mfa, now_require_mfa) = self._apply_patch(
            ws, data, actor=request.user, security=True
        )
        if err:
            return err
        # The sweep asks auth about every member, so it runs after the
        # commit; lifting the suspensions ran inside it (_apply_patch).
        if now_require_mfa and not was_require_mfa:
            services.enforce_require_mfa(locked)
        return StapelResponse(
            self.get_response_serializer_class()(
                _workspace_to_dto(
                    locked,
                    my_role=membership.role,
                    mfa_enforcement=_mfa_enforcement_to_dto(locked),
                )
            )
        )

    def _apply_patch(self, ws, data, *, actor, security=False):
        """Write the PATCH onto the LOCKED row; ``(error, row, (was, now))``.

        Everything is decided again under the workspace lock: the actor's
        mandate (a removal or demotion committed since ``_resolve`` answers
        the door's own 403), and the settings merge, which is made against
        the locked row so a concurrent change (join code, security block)
        is kept rather than overwritten by the copy read before the lock.
        A PATCH that came in through the ordinary branch never changes the
        security block, even when a concurrent change makes its keys differ.
        With *security*, the audit record and lifting ``no_mfa``
        suspensions (``require_mfa`` switched off) commit with the change.
        """
        capabilities = ("workspace.update",) + (
            ("workspace.security.manage",) if security else ()
        )
        with transaction.atomic():
            locked = services.lock_workspace(ws)
            if locked is None:
                return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND), None, (False, False)
            try:
                for capability in capabilities:
                    services._reverify_actor(locked.pk, actor, capability)
            except services.ActorMandateLost as lost:
                return _mandate_lost(lost), None, (False, False)
            before = copy.deepcopy((locked.settings or {}).get("security"))
            was_require_mfa = services.security_settings_for(locked).require_mfa
            new_slug = getattr(data, "slug", None)
            if new_slug and new_slug != locked.slug:
                if Workspace.objects.filter(slug=new_slug).exclude(id=locked.id).exists():
                    return StapelErrorResponse(400, ERR_400_SLUG_TAKEN), None, (False, False)
                locked.slug = new_slug
            if getattr(data, "name", None):
                locked.name = data.name
            patch = getattr(data, "settings", None)
            if patch is not None:
                merged = services.merge_settings_patch(locked.settings, patch)
                if not security:
                    merged.pop("security", None)
                    if before is not None:
                        merged["security"] = before
                locked.settings = merged
            locked.save()
            now_require_mfa = services.security_settings_for(locked).require_mfa
            if security:
                services.record_security_settings_change(
                    workspace=locked,
                    actor=actor,
                    before=before,
                    after=(locked.settings or {}).get("security"),
                )
                if was_require_mfa and not now_require_mfa:
                    services.lift_no_mfa_suspensions(locked)
        return None, locked, (was_require_mfa, now_require_mfa)

    @extend_schema(responses={204: None})
    def delete(self, request, workspace_id):  # noqa: R007
        """End a workspace — the transition itself lives in the service.

        The view's whole job here is authority (owner, and only owner) and
        turning the service's typed refusal back into the keyed 409 the
        frontend routes on. The write, the event and the audit line are one
        indivisible act in ``services.delete_workspace``, because a second
        door into this transition is a second chance to forget the record.
        """
        ws, membership, err = self._resolve(request, workspace_id)
        if err:
            return err
        if not role_at_least(membership.role, Role.OWNER):
            return StapelErrorResponse(403, ERR_403_FORBIDDEN_WORKSPACE)
        try:
            services.delete_workspace(
                workspace=ws, actor=request.user, reverify_actor=True
            )
        except services.WorkspaceDeletionRefused as refusal:
            return StapelErrorResponse(409, refusal.code)
        except services.ActorMandateLost as lost:
            return _mandate_lost(lost)
        except Workspace.DoesNotExist:
            return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        return StapelResponse(status=status.HTTP_204_NO_CONTENT)


class MemberPagination(AnchorPagination):
    """Anchor pagination for the member list.

    Workspace members carry no ``created_at``; ``invited_at`` (``auto_now_add``)
    IS the membership's creation timestamp — the direct analog of the ETALON
    modules' ``CreatedAtAnchorPagination`` (stapel-notifications /
    stapel-tasks). ``AnchorPagination`` supports only a single monotonic anchor
    (no composite ``name,id``), so the former display-name sort is dropped in
    favour of this stable, insertion-safe anchor: cursor windows must not shift
    under concurrent writes (stapel-core mandate; CHANGELOG 0.4.0).
    """

    anchor_field = "invited_at"
    ordering = "-invited_at"
    page_size = 100
    max_page_size = 500


@extend_schema(tags=["Members"])
class MemberListView(SerializerSeamsMixin, APIView):
    permission_classes = [permissions.IsAuthenticated]
    # `members.view` capability check in the body; a guest is not a member of
    # anything, so it never reaches the roster. Same reasoning as
    # WorkspaceDetailView.
    stapel_anonymous_access = ANONYMOUS_DENIED
    pagination_class = MemberPagination
    response_serializer_class = MemberResponseSerializer

    @extend_schema(
        responses={200: MemberResponseSerializer(many=True)},
        parameters=[
            OpenApiParameter(
                name="search",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Case-insensitive substring filter matched against a "
                    "member's email OR display name (full name / username). "
                    "Lets a people-picker filter server-side instead of "
                    "pulling every member."
                ),
            ),
        ],
    )
    def get(self, request, workspace_id):  # noqa: R007
        # List workspace members, anchor-paginated (stapel-core mandate:
        # limit/offset windows are forbidden — they slip rows under concurrent
        # writes). The paginator emits anchor/limit/direction and orders by the
        # -invited_at cursor. (No docstring here on purpose: drf-spectacular
        # turns a method docstring into the OpenAPI operation description, which
        # would break this module's byte-identity with the monolith contract
        # slice.)
        #   * search — case-insensitive substring on email OR display name
        #              (full name / username); lets a people-picker filter
        #              server-side instead of pulling every member (BACKLOG G12).
        err = _capability_check(
            get_membership(workspace_id, request.user.id, include_suspended=True),
            "members.view",
        )
        if err:
            return err
        members = (
            WorkspaceMember.objects.filter(workspace_id=workspace_id)
            .select_related("user")
            .annotate(_display_name=_member_display_name_expr())
        )
        search = (request.query_params.get("search") or "").strip()
        if search:
            members = members.filter(
                Q(_display_name__icontains=search)
                | Q(user__email__icontains=search)
            )
        paginator = MemberPagination()
        page = paginator.paginate_queryset(members, request)
        response_cls = self.get_response_serializer_class()
        names = _member_display_names(page)
        items = [
            response_cls(
                _member_to_dto(
                    m, names.get(str(m.user_id)), viewer_id=request.user.id
                )
            ).data
            for m in page
        ]
        return paginator.get_paginated_response(items)


@extend_schema(tags=["Members"])
class MemberInviteView(BillingSeamMixin, SerializerSeamsMixin, APIView):
    permission_classes = [permissions.IsAuthenticated]
    # `members.invite` capability check in the body — a guest has no
    # membership and therefore no role that could carry it.
    stapel_anonymous_access = ANONYMOUS_DENIED
    request_serializer_class = MemberInviteRequestSerializer
    response_serializer_class = MemberInviteResponseSerializer

    @extend_schema(
        request=MemberInviteRequestSerializer,
        responses={201: MemberInviteResponseSerializer},
    )
    def post(self, request, workspace_id):  # noqa: R007
        ws = Workspace.objects.filter(id=workspace_id, deleted_at__isnull=True).first()
        if not ws:
            return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        membership = get_membership(ws.id, request.user.id, include_suspended=True)
        err = _capability_check(membership, "members.invite")
        if err:
            return err
        ser = self.get_request_serializer_class()(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        # Rank-gard (mandate-model vardict 2026-08-03): `members.invite`
        # says "may invite at all", not "up to which rank" — a role below
        # admin that also carries the capability must not hand out a rank
        # above its own holder's.
        err = _rank_check(membership.role, data.role)
        if err:
            return err
        # Entitlement seam (spec §D2): capability first ("may YOU", 403),
        # then the org's plan ceiling ("may the ORG", 402). Seats = accepted
        # + pending live invitations + the invitations about to be created,
        # counted and taken in ONE locked transaction (WORK-02) — a check
        # here and a write afterwards is a seat two batches can both sell.
        try:
            invitations = services.invite_members(
                workspace=ws,
                emails=data.emails,
                phones=getattr(data, "phones", None) or [],
                payload=getattr(data, "payload", None),
                role=data.role,
                invited_by=request.user,
                display_name=getattr(data, "display_name", None),
                reverify_actor=True,
            )
        except services.ActorMandateLost as lost:
            return _mandate_lost(lost)
        except entitlements.EntitlementDenied as denied:
            limit = denied.result.limit
            return StapelErrorResponse(
                402,
                ERR_402_MEMBER_LIMIT_REACHED,
                params={"limit": limit if limit is not None else 0},
            )
        except Workspace.DoesNotExist:
            return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        return StapelResponse(
            self.get_response_serializer_class()(
                MemberInviteResponse(
                    invitations=[_invitation_to_dto(i) for i in invitations]
                )
            ),
            status=status.HTTP_201_CREATED,
        )


class InvitationPagination(AnchorPagination):
    """Anchor pagination for the workspace invitation list (#109).

    ``created_at`` (``auto_now_add``) is the invitation's own creation
    timestamp — the same ETALON ``CreatedAtAnchorPagination`` shape the
    member list uses over ``invited_at``. Anchor, not limit/offset
    (stapel-core mandate): an admin working through a long pending list
    while invites are still being sent must not have rows slip under the
    window.
    """

    anchor_field = "created_at"
    ordering = "-created_at"
    page_size = 100
    max_page_size = 500


#: ``status`` filter values of the invitation list → the canonical
#: predicate each one means. The predicates live in
#: :class:`~stapel_workspaces.models.InvitationQuerySet` and are the ONLY
#: place the lifecycle columns are spelled (``tests/
#: test_lifecycle_predicates.py`` fails the build on a hand-written copy) —
#: this map is a vocabulary for the wire, not a second definition.
INVITATION_LIST_FILTERS = {
    # The default and the reason this endpoint exists: live, actionable,
    # seat-reserving invitations — "who has not accepted yet".
    "pending": lambda qs: qs.pending(),
    # Everything that never became a membership, for ANY reason: pending
    # plus declined, revoked and expired. The audit view of the same
    # question — an admin chasing a hire wants to see the decline.
    "never_accepted": lambda qs: qs.never_accepted(),
    # The full history of the workspace, accepted rows included.
    "all": lambda qs: qs,
}


@extend_schema(tags=["Members"])
class WorkspaceInvitationListView(SerializerSeamsMixin, APIView):
    """Who was invited and has not accepted (#109).

    Before this endpoint an admin could send invitations and never see
    them again: acceptance produced a member row, and everything else —
    the unopened mail, the wrong address, the person who declined — was
    invisible from the product. The roster answered "who is in"; nothing
    answered "who is still out, and since when".

    Gated on ``members.invite``: the mandate that creates invitations is
    the mandate that sees and manages them. Reading the list is strictly
    less than sending one, so no separate capability is minted — a role
    that may invite but may not audit its own invitations would be a
    distinction without a use.

    The invite token is never in the response. It is a bearer credential;
    a list endpoint that carried it would hand every admin a working login
    link for every invited address.
    """

    permission_classes = [permissions.IsAuthenticated]
    # `members.invite` capability check in the body — a guest holds no
    # membership and therefore no role that could carry it.
    stapel_anonymous_access = ANONYMOUS_DENIED
    pagination_class = InvitationPagination
    response_serializer_class = InvitationResponseSerializer

    @extend_schema(
        responses={200: InvitationResponseSerializer(many=True)},
        parameters=[
            OpenApiParameter(
                name="status",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                enum=sorted(INVITATION_LIST_FILTERS),
                description=(
                    "Which invitations to return. `pending` (default) — "
                    "live, actionable, seat-reserving ones, i.e. who has "
                    "not accepted yet. `never_accepted` — those plus the "
                    "declined, revoked and expired ones. `all` — the full "
                    "history, accepted rows included."
                ),
            ),
            OpenApiParameter(
                name="search",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description=(
                    "Case-insensitive substring filter on the invited "
                    "email address or phone number."
                ),
            ),
        ],
    )
    def get(self, request, workspace_id):  # noqa: R007
        # (No docstring on the method on purpose: drf-spectacular turns a
        # method docstring into the OpenAPI operation description, and the
        # class docstring above is already the operation's description.)
        ws = Workspace.objects.filter(id=workspace_id, deleted_at__isnull=True).first()
        if not ws:
            return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        err = _capability_check(
            get_membership(ws.id, request.user.id, include_suspended=True),
            "members.invite",
        )
        if err:
            return err
        wanted = (request.query_params.get("status") or "pending").strip()
        predicate = INVITATION_LIST_FILTERS.get(wanted)
        if predicate is None:
            return StapelErrorResponse(
                400, "error.400.field.invalid_choice", params={"field": "status"}
            )
        invitations = predicate(ws.invitations.all())
        search = (request.query_params.get("search") or "").strip()
        if search:
            invitations = invitations.filter(
                Q(email__icontains=search) | Q(phone__icontains=search)
            )
        paginator = self.pagination_class()
        page = paginator.paginate_queryset(invitations, request)
        response_cls = self.get_response_serializer_class()
        items = [response_cls(_invitation_to_dto(i)).data for i in page]
        return paginator.get_paginated_response(items)


class WorkspaceInvitationActionView(BillingSeamMixin, SerializerSeamsMixin, APIView):
    """Shared resolution for the admin-side invitation actions (#109).

    Both actions answer with the SAME 404 for an unknown invitation UUID
    and for a real invitation belonging to a different workspace: the
    invitation id is scoped to the workspace in the URL, and an admin of
    one org must not be able to probe another org's invitation ids by the
    shape of the error.
    """

    permission_classes = [permissions.IsAuthenticated]
    # Capability check in `_resolve`; a guest has no membership, so 403
    # before any invitation row is read.
    stapel_anonymous_access = ANONYMOUS_DENIED
    response_serializer_class = InvitationResponseSerializer

    #: Which mandate this action demands. `members.invite` for the actions
    #: that create or end an invitation (revoke, resend); the name-edit
    #: PATCH overrides it — see InvitationNameView for why renaming is the
    #: members mandate rather than the invite one.
    capability = "members.invite"

    def _resolve(self, request, workspace_id, invitation_id):
        ws = Workspace.objects.filter(id=workspace_id, deleted_at__isnull=True).first()
        if not ws:
            return None, None, StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        err = _capability_check(
            get_membership(ws.id, request.user.id, include_suspended=True),
            self.capability,
        )
        if err:
            return None, None, err
        inv = WorkspaceInvitation.objects.filter(
            pk=invitation_id, workspace_id=ws.id
        ).first()
        if inv is None:
            return None, None, StapelErrorResponse(404, ERR_404_INVITATION_NOT_FOUND)
        return ws, inv, None


@extend_schema(tags=["Members"])
class InvitationRevokeView(WorkspaceInvitationActionView):
    """Withdraw a live invitation (#109).

    The workspace's terminal "no", the mirror of the invitee's decline —
    the two stay distinguishable in ``status`` forever. The seat the
    invitation reserved is freed on commit.

    Only a **pending** invitation is revocable: an accepted one produced a
    membership (remove the member instead), a declined or already-revoked
    one is terminal, and an expired one is already harmless. Each of those
    gets its own error key rather than a shrug.

    The transition is a compare-and-set under a row lock, not a blind
    write: an accept committing between this view's state check and the
    lock wins, and the revocation then fails honestly with
    ``error.400.invitation_already_used``. The reverse — a revocation
    committing between an accept's check and its lock — is the race fixed
    in 0.10.0, and it is the same predicate holding both ends.
    """

    @extend_schema(request=None, responses={200: InvitationResponseSerializer})
    def post(self, request, workspace_id, invitation_id):  # noqa: R007
        ws, inv, err = self._resolve(request, workspace_id, invitation_id)
        if err:
            return err
        err = _invitation_state_error(inv)
        if err:
            return err
        try:
            inv = services.revoke_invitation(
                invitation=inv, revoked_by=request.user, reverify_actor=True
            )
        except services.ActorMandateLost as lost:
            return _mandate_lost(lost)
        except ValueError:
            # Lost the compare-and-set: a terminal transition committed
            # between the check above and the row lock.
            inv.refresh_from_db()
            return _invitation_state_error(inv) or StapelErrorResponse(
                400, ERR_400_INVITATION_ALREADY_USED
            )
        return StapelResponse(
            self.get_response_serializer_class()(_invitation_to_dto(inv))
        )


@extend_schema(tags=["Members"])
class InvitationResendView(WorkspaceInvitationActionView):
    """Send the invitation email again (#109).

    Accepts an **expired** invitation on purpose — a dead TTL is the most
    common reason to resend — and refuses the three stored terminal states,
    which are decisions rather than delivery failures. The TTL restarts, so
    the invitee has the full window again from the letter that just went
    out.

    Reviving an expired invitation re-reserves a seat, so the plan ceiling
    is re-checked here exactly as it is on invite: capability first ("may
    YOU", 403), then the org's plan ("may the ORG", 402). An invitation
    that is already pending costs no additional seat and is never blocked
    by that check.

    Then the cooldown ("may we mail this PERSON again yet", 429). It is
    read here and enforced again inside the service's row lock, the same
    two-level shape the state check already has: the view answers a number
    the admin can read, the lock is what actually makes two simultaneous
    presses send one letter.

    The token is NOT rotated by default from 0.23 — the invitee's existing
    link keeps working, because the resend goes to the same mailbox that
    link is already sitting in. See
    ``STAPEL_WORKSPACES["INVITATION_ROTATE_TOKEN_ON_RESEND"]``.
    """

    @extend_schema(request=None, responses={200: InvitationResponseSerializer})
    def post(self, request, workspace_id, invitation_id):  # noqa: R007
        ws, inv, err = self._resolve(request, workspace_id, invitation_id)
        if err:
            return err
        err = _invitation_terminal_error(inv)
        if err:
            return err
        # A live invitation already occupies its seat; a revived expired one
        # does not yet, so it costs one more.
        additional = 0 if inv.status == InvitationStatus.PENDING else 1
        verdict = entitlements.check_org_entitlement(
            ws,
            entitlements.ENT_MEMBERS_MAX,
            quantity=entitlements.member_seats_quantity(ws, additional=additional),
        )
        if not verdict.allowed:
            return StapelErrorResponse(
                402,
                ERR_402_MEMBER_LIMIT_REACHED,
                params={"limit": verdict.limit if verdict.limit is not None else 0},
            )
        remaining = services.resend_cooldown_remaining(inv)
        if remaining:
            return _resend_cooldown_response(remaining)
        try:
            inv = services.resend_invitation(invitation=inv, actor=request.user)
        except services.ActorMandateLost as lost:
            return _mandate_lost(lost)
        except entitlements.EntitlementDenied as denied:
            # Lost the seat race: the plan filled up between the check
            # above and the reservation inside the lock.
            limit = denied.result.limit
            return StapelErrorResponse(
                402,
                ERR_402_MEMBER_LIMIT_REACHED,
                params={"limit": limit if limit is not None else 0},
            )
        except services.InvitationResendCooldown as exc:
            # Lost the other race the lock guards: a concurrent resend
            # claimed the window between the read above and the lock.
            return _resend_cooldown_response(exc.retry_after)
        except services.PhoneInvitationsDisabled as off:
            return StapelErrorResponse(400, off.error_key)
        except ValueError:
            inv.refresh_from_db()
            return _invitation_terminal_error(inv) or StapelErrorResponse(
                400, ERR_400_INVITATION_ALREADY_USED
            )
        return StapelResponse(
            self.get_response_serializer_class()(_invitation_to_dto(inv))
        )


@extend_schema(tags=["Members"])
class MemberProvisionView(BillingSeamMixin, SerializerSeamsMixin, APIView):
    """Provision an org-created (synthetic) member (org-program spec §C1).

    The org mints its own login/password account: full username is
    ``{workspace_slug}/{username_local}`` (namespaced — the slug is
    globally unique, so orgs cannot collide), the account is created by
    ``auth.provision_user`` with the workspace's first-login policy
    (``settings.security.provisioned_user_policy``: forced password change
    or mandatory MFA enrollment) and joins immediately
    (``accepted_at=now``, ``provisioned=True``).

    Gate stack, in order: HIGH step-up (``@requires_verification``, scope
    ``sensitive`` — the same store as admin step-up) → capability
    ``members.provision`` (403) → entitlement ``workspaces.provision_user``
    (402; an unreachable billing answers 503, not allow) → optional
    per-user debit
    (``STAPEL_WORKSPACES["PROVISION_USER_CREDITS"]`` > 0).

    Credentials: a synthetic account normally has no email — when the
    request omits ``email``, the server-generated password comes back in
    the response (``generated_password``) exactly once and no letter is
    sent. With ``email``, the ``workspace.provisioned_account`` letter
    carries the credentials as well. Auth's structured failures pass
    through keyed (``error.409.username_taken`` / auth's 400s); auth not
    wired → honest 503, this seam never degrades to allow.
    """

    permission_classes = [permissions.IsAuthenticated]
    # The strictest surface in this module, and a guest fails it twice over:
    # `@requires_verification(scope="sensitive")` demands a HIGH step-up an
    # anonymous account has no factor to satisfy, and `members.provision`
    # demands a membership it does not have.
    stapel_anonymous_access = ANONYMOUS_DENIED
    request_serializer_class = ProvisionMemberRequestSerializer
    response_serializer_class = ProvisionMemberResponseSerializer

    @extend_schema(
        request=ProvisionMemberRequestSerializer,
        responses={201: ProvisionMemberResponseSerializer},
    )
    @requires_verification(scope="sensitive")
    def post(self, request, workspace_id):  # noqa: R007
        ws = Workspace.objects.filter(id=workspace_id, deleted_at__isnull=True).first()
        if not ws:
            return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        membership = get_membership(ws.id, request.user.id, include_suspended=True)
        err = _capability_check(membership, "members.provision")
        if err:
            return err
        ser = self.get_request_serializer_class()(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        # Rank-gard (mandate-model vardict 2026-08-03): `members.provision`
        # says "may provision at all", not "up to which rank" — same ceiling
        # as invite/role-change.
        err = _rank_check(membership.role, data.role)
        if err:
            return err
        # Entitlement seam (spec §D2): capability first ("may YOU", 403),
        # then the org's plan ("may the ORG", 402). Boolean key — plans
        # either include org-provisioned users or not.
        verdict = entitlements.check_org_entitlement(
            ws, entitlements.ENT_PROVISION_USER
        )
        if not verdict.allowed:
            return StapelErrorResponse(402, ERR_402_ENTITLEMENT_REQUIRED)
        try:
            member, username, generated_password = services.provision_member(
                workspace=ws,
                username_local=data.username_local,
                role=data.role,
                provisioned_by=request.user,
                password=getattr(data, "password", None),
                display_name=getattr(data, "display_name", None),
                email=getattr(data, "email", None),
                reverify_actor=True,
            )
        except services.ActorMandateLost as lost:
            return _mandate_lost(lost)
        except entitlements.EntitlementDenied:
            # The per-user debit was refused (e.g. insufficient credits).
            return StapelErrorResponse(402, ERR_402_ENTITLEMENT_REQUIRED)
        except services.ProvisionError as failure:
            # Structured auth failure, passed through keyed — the status
            # is encoded in the key itself (error.<status>.<name>).
            return StapelErrorResponse(
                _status_of_error_key(failure.error_key), failure.error_key
            )
        except (FunctionNotRegistered, FunctionRouteNotConfigured):
            return StapelErrorResponse(503, ERR_503_AUTH_UNAVAILABLE)
        return StapelResponse(
            self.get_response_serializer_class()(
                ProvisionMemberResponse(
                    user_id=member.user_id,
                    username=username,
                    role=member.role,
                    generated_password=generated_password,
                )
            ),
            status=status.HTTP_201_CREATED,
        )


def _status_of_error_key(error_key: str, default: int = 400) -> int:
    """HTTP status encoded in a canonical ``error.<status>.<name>`` key."""
    try:
        return int(error_key.split(".")[1])
    except (IndexError, ValueError):
        return default


@extend_schema(tags=["Members"])
class MemberDetailView(SerializerSeamsMixin, APIView):
    permission_classes = [permissions.IsAuthenticated]
    # `members.role.change` / `members.remove` capability checks in
    # `_resolve`; a guest has no membership, so 403 before any member row is
    # read.
    stapel_anonymous_access = ANONYMOUS_DENIED
    request_serializer_class = MemberUpdateRequestSerializer
    response_serializer_class = MemberResponseSerializer

    def _resolve(self, request, workspace_id, user_id, capability):
        err = _capability_check(
            get_membership(workspace_id, request.user.id, include_suspended=True),
            capability,
        )
        if err:
            return None, err
        member = WorkspaceMember.objects.filter(
            workspace_id=workspace_id, user_id=user_id
        ).first()
        if not member:
            return None, StapelErrorResponse(404, ERR_404_MEMBER_NOT_FOUND)
        return member, None

    @extend_schema(
        request=MemberUpdateRequestSerializer,
        responses={200: MemberResponseSerializer},
    )
    def patch(self, request, workspace_id, user_id):  # noqa: R007
        member, err = self._resolve(
            request, workspace_id, user_id, "members.role.change"
        )
        if err:
            return err
        ser = self.get_request_serializer_class()(data=request.data)
        ser.is_valid(raise_exception=True)
        new_role = ser.validated_data.role
        # Only owners may grant the OWNER role or change an owner's role —
        # otherwise any admin can promote themselves to owner. Hardcoded on
        # the `owner` role, NOT on a capability (spec §A1 invariant).
        if (new_role == Role.OWNER or member.role == Role.OWNER) and not require_role(
            workspace_id, request.user.id, Role.OWNER
        ):
            return StapelErrorResponse(403, ERR_403_FORBIDDEN_WORKSPACE)
        # Rank-gard (mandate-model vardict 2026-08-03): the capability check
        # in `_resolve` only proved "may change roles at all", not "up to
        # which rank" — see `_rank_check`. The owner-only gate above already
        # covers every OWNER-involving case (an owner's own rank never
        # exceeds itself), so this only bites the general case: a role
        # below admin that also carries `members.role.change` handing out a
        # rank above its own holder's.
        actor_membership = get_membership(workspace_id, request.user.id)
        err = _rank_check(actor_membership.role, new_role) if actor_membership else None
        if err:
            return err
        err = _target_rank_check(workspace_id, request.user.id, member.role)
        if err:
            return err
        # The last-owner invariant is NOT decided here: `services.
        # change_member_role` re-reads it under the workspace lock, because
        # "another owner exists" stops being true the moment a concurrent
        # demotion commits (WORK-02).
        try:
            member = services.change_member_role(
                member=member, new_role=new_role, actor=request.user,
                reverify_actor=True,
            )
        except services.ActorMandateLost as lost:
            return _mandate_lost(lost)
        except services.LastOwnerError:
            return StapelErrorResponse(403, ERR_403_LAST_OWNER)
        except WorkspaceMember.DoesNotExist:
            return StapelErrorResponse(404, ERR_404_MEMBER_NOT_FOUND)
        # Other services cache membership lookups — drop the stale role.
        invalidate_membership_cache(workspace_id, user_id, absence_is_normal=True)
        workspace_member_changed.send(
            sender=WorkspaceMember,
            workspace=member.workspace,
            user=member.user,
            role=member.role,
            action="updated",
        )
        return StapelResponse(
            self.get_response_serializer_class()(
                _member_to_dto(
                    member, _member_display_names([member]).get(str(member.user_id)),
                    viewer_id=request.user.id,
                )
            )
        )

    @extend_schema(responses={204: None})
    def delete(self, request, workspace_id, user_id):  # noqa: R007
        member, err = self._resolve(request, workspace_id, user_id, "members.remove")
        if err:
            return err
        # Only owners may remove an owner.
        if member.role == Role.OWNER and not require_role(
            workspace_id, request.user.id, Role.OWNER
        ):
            return StapelErrorResponse(403, ERR_403_FORBIDDEN_WORKSPACE)
        err = _target_rank_check(workspace_id, request.user.id, member.role)
        if err:
            return err
        # Same as the demotion above: the surviving-owner question is
        # answered inside the workspace lock, not from this snapshot.
        try:
            workspace, removed_user, removed_role = services.remove_member(
                member=member, actor=request.user, reverify_actor=True
            )
        except services.ActorMandateLost as lost:
            return _mandate_lost(lost)
        except services.LastOwnerError:
            return StapelErrorResponse(403, ERR_403_LAST_OWNER)
        except WorkspaceMember.DoesNotExist:
            return StapelErrorResponse(404, ERR_404_MEMBER_NOT_FOUND)
        # Other services cache membership lookups — drop the stale entry.
        invalidate_membership_cache(workspace_id, user_id, absence_is_normal=True)
        workspace_member_changed.send(
            sender=WorkspaceMember,
            workspace=workspace,
            user=removed_user,
            role=removed_role,
            action="removed",
        )
        return StapelResponse(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Members"])
class MemberPasswordResetView(SerializerSeamsMixin, APIView):
    """Reset a member's password on the organization's order (#110).

    Five questions this endpoint has to answer out loud, because a
    password reset is an account takeover performed on purpose and every
    one of them is a way to get it wrong.

    **Who may do it.** A mandate, not a session: capability
    ``members.password.reset`` (builtin ``admin`` and ``owner``), declared
    ``high``, so ``@requires_verification(scope="sensitive")`` demands a
    fresh step-up on top — an ambient cookie is not enough to hand
    somebody else's account over. Only an owner may reset an OWNER's
    password, the same hardcoded owner protection role changes and
    removals carry: otherwise an admin resets the owner and inherits the
    organization. And auth refuses a staff/superuser target outright
    (``error.403.privileged_account``) — org admin is a role inside one
    workspace, deployment staff is a role above every workspace, and the
    first must never be a route to the second.

    **Whether the user finds out.** Always. A
    ``workspace.member_password_reset`` letter names the workspace and the
    admin who did it — a reset is indistinguishable from a takeover
    unless the account holder is told which one it was. ``notified`` in
    the response says honestly whether a channel existed; the letter
    never carries the new password (see
    :func:`~stapel_workspaces.services.reset_member_password`).

    **Whether the new password is temporary.** Always — the server
    decides: ``password_change`` plus whatever else the workspace's
    ``provisioned_user_policies`` (#90) demands. A password the admin knows
    must stop working the first time it is used, and since auth 0.15.0 that
    demand holds on every session-issuance path. The request cannot name
    or suppress policies.

    **Whose account.** Only a member this workspace PROVISIONED
    (``WorkspaceMember.provisioned``). An invited member joined with an
    account of their own; resetting it would hand the org a stranger's
    credentials. Everybody else gets the same 404 as a stranger.

    **Whether it is an existence oracle.** No: a target that is not a
    resettable member of THIS workspace — an unknown UUID, a real account
    that is not a member, a member of a different workspace, or the
    caller's own id — all get one byte-identical 404. And the capability
    check runs before any target lookup, so a caller without the mandate
    learns nothing at all about anybody. ``tests/
    test_api_member_password_reset.py`` compares those responses byte for
    byte.

    **Whether it is logged with the actor.** Twice, on purpose:
    ``workspace.member_password_reset`` through the transactional outbox
    (the org's activity log) and auth's own ``AuthAuditLog`` row carrying
    ``actor_id`` and ``via=admin_reset`` (the deployment's security
    journal). Neither carries credential material.

    Own password: use auth's ``POST /password/change/``. This endpoint is
    for acting on somebody else, and answers about yourself with the same
    404 as about a stranger.
    """

    permission_classes = [permissions.IsAuthenticated]
    # A guest fails it twice over, like provisioning: no step-up factor to
    # satisfy `sensitive`, and no membership to carry the capability.
    stapel_anonymous_access = ANONYMOUS_DENIED
    request_serializer_class = MemberPasswordResetRequestSerializer
    response_serializer_class = MemberPasswordResetResponseSerializer

    def _resolve_target(self, request, workspace_id, user_id):
        """The workspace, the target member, or the ONE refusal shape.

        Order is the security property. The capability is checked before
        any row is read, so a caller without the mandate cannot use this
        endpoint to ask questions. Everything after that which is not a
        resettable member of this workspace collapses into a single
        ``member_not_found``.
        """
        ws = Workspace.objects.filter(id=workspace_id, deleted_at__isnull=True).first()
        if not ws:
            return None, None, StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        err = _capability_check(
            get_membership(ws.id, request.user.id, include_suspended=True),
            "members.password.reset",
        )
        if err:
            return None, None, err
        member = WorkspaceMember.objects.filter(
            workspace_id=ws.id, user_id=user_id
        ).first()
        # Yourself is not in the set this endpoint acts on, and says so
        # with the same answer as every other target outside it — there is
        # nothing to learn from the difference, and one shape is one shape.
        # Neither is an account this workspace did not create: an invited
        # member brought an existing account (with its own life, other
        # workspaces, its own recovery) and joining an org does not hand the
        # org that account's credentials. Only provisioned members.
        if (
            member is None
            or str(member.user_id) == str(request.user.id)
            or not member.provisioned
        ):
            return None, None, StapelErrorResponse(404, ERR_404_MEMBER_NOT_FOUND)
        return ws, member, None

    @extend_schema(
        request=MemberPasswordResetRequestSerializer,
        responses={200: MemberPasswordResetResponseSerializer},
    )
    @requires_verification(scope="sensitive")
    def post(self, request, workspace_id, user_id):  # noqa: R007
        ws, member, err = self._resolve_target(request, workspace_id, user_id)
        if err:
            return err
        # Only an owner may reset an owner's password — the same hardcoded
        # owner protection as role changes and removals. Not folded into
        # the 404: who owns the workspace is on the roster this caller can
        # already read, so nothing leaks, and an admin who tried deserves
        # to know why it was refused.
        if member.role == Role.OWNER and not require_role(
            ws.id, request.user.id, Role.OWNER
        ):
            return StapelErrorResponse(403, ERR_403_FORBIDDEN_WORKSPACE)
        err = _target_rank_check(ws.id, request.user.id, member.role)
        if err:
            return err
        ser = self.get_request_serializer_class()(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        try:
            generated, revoked, applied, notified = services.reset_member_password(
                workspace=ws,
                member=member,
                reset_by=request.user,
                password=getattr(data, "password", None),
                reason=getattr(data, "reason", None),
                reverify_actor=True,
            )
        except services.ActorMandateLost as lost:
            return _mandate_lost(lost)
        except services.ProvisionError as failure:
            # Auth's structured refusal, passed through keyed — the status
            # is encoded in the key (error.403.privileged_account,
            # error.404.not_found, error.400.bad_request).
            return StapelErrorResponse(
                _status_of_error_key(failure.error_key), failure.error_key
            )
        except (FunctionNotRegistered, FunctionRouteNotConfigured):
            return StapelErrorResponse(503, ERR_503_AUTH_UNAVAILABLE)
        return StapelResponse(
            self.get_response_serializer_class()(
                MemberPasswordResetResponse(
                    user_id=member.user_id,
                    generated_password=generated,
                    sessions_revoked=revoked,
                    first_login_policies_applied=applied,
                    notified=notified,
                )
            )
        )


#: "May this actor manage this workspace's PEOPLE" — the capability the
#: role-change PATCH already gates on (builtin: owner via "*", admin
#: explicitly; member/viewer do not hold it). Both name-edit endpoints share
#: it ON PURPOSE, and deliberately do not take the invitation surface's
#: `members.invite`: the member's name and the pending invitation's name
#: hint are the SAME name on either side of acceptance (the hint is copied
#: onto the membership at accept). A registry that split the two would let a
#: custom role fix a name that silently reverts the moment the person
#: accepts — a distinction the product does not draw and cannot explain.
CAPABILITY_MANAGE_PEOPLE = "members.role.change"


class DisplayNameEditMixin(SerializerSeamsMixin):
    """Shared body of the roster's two name-edit PATCHes.

    An owner/admin fixes how a person is shown to the workspace — a typo in
    the name an org admin typed at invite time, a legal-name change, a
    provisioned account created as "user-4831" — without waiting for that
    person to do it themselves. Deliberately NOT a self-service surface:
    the person's own name editor is stapel-profiles' ``PATCH /me``, and this
    one exists because a roster with wrong names on it is the org's problem,
    not only the named person's.
    """

    permission_classes = [permissions.IsAuthenticated]
    # A guest holds no WorkspaceMember row anywhere, so `_capability_check`
    # answers 403 forbidden_workspace before any row of anybody's is read.
    # The declaration does not add the gate; it makes it readable from the
    # class header (see this module's docstring).
    stapel_anonymous_access = ANONYMOUS_DENIED
    request_serializer_class = DisplayNameUpdateRequestSerializer
    response_serializer_class = DisplayNameResponseSerializer

    def _clean_name(self, request) -> str:
        """The trimmed, canon-checked name from the body.

        Raises DRF's ValidationError (→ 400) carrying either the column
        ceiling's ``error.400.field.max_length`` or one of
        stapel-profiles' own ``error.400.display_name_*`` keys — see
        ``DisplayNameUpdateRequestSerializer``.
        """
        ser = self.get_request_serializer_class()(data=request.data)
        ser.is_valid(raise_exception=True)
        return ser.validated_data.display_name or ""

    def _stored(self, display_name: str):
        return StapelResponse(
            self.get_response_serializer_class()(
                DisplayNameResponse(display_name=display_name)
            )
        )


@extend_schema(tags=["Members"])
class MemberNameView(DisplayNameEditMixin, APIView):
    """``PATCH <ws>/members/<user_id>/name`` — correct a member's display name.

    Writes the CANONICAL name: stapel-profiles' ``Profile.display_name``,
    through the named write that module publishes
    (``profiles.set_display_name``, called by
    ``services.set_profile_display_name``), which validates against its own
    canon and publishes ``profile.changed`` so every consumer of that name
    follows. Topology-independent: the same call runs in-process in a
    monolith and over the configured route where profiles is its own
    container. Until 0.21.0 it was dotted-path symbol resolution instead,
    and this endpoint simply did not work in a split deployment.

    NOT ``WorkspaceMember.display_name_hint``: the hint is a pre-profile
    placeholder, copied once at creation and dark from the moment a real
    profile exists (see its docstring in ``models.py``). Writing it would
    produce a correction the roster shows and nothing else in the product
    ever does — including, eventually, the roster.

    Where the write cannot be performed the answer is a 503 that names its
    own cause — ``error.503.profiles_not_configured`` when this deployment
    has neither a provider nor a route (an operator's job, and it will not
    heal on its own), ``error.503.profiles_unavailable`` when the call was
    made and failed — never a 200 over a write that did not happen.

    Only an owner may rename an owner — the same hardcoded owner protection
    that role changes, removals and password resets carry. Renaming is not
    escalation, but an admin relabelling the owner of the organization on
    every screen in the product is close enough to the same act to answer
    the same way.
    """

    @extend_schema(
        request=DisplayNameUpdateRequestSerializer,
        responses={200: DisplayNameResponseSerializer},
    )
    def patch(self, request, workspace_id, user_id):  # noqa: R007
        err = _capability_check(
            get_membership(workspace_id, request.user.id, include_suspended=True),
            CAPABILITY_MANAGE_PEOPLE,
        )
        if err:
            return err
        # Scoped to THIS workspace: an admin of another org holds no
        # capability here and never reaches this line, and a user who is a
        # member somewhere else is simply not in this set — one 404, the
        # same one an unknown UUID gets.
        member = WorkspaceMember.objects.filter(
            workspace_id=workspace_id, user_id=user_id
        ).first()
        if member is None:
            return StapelErrorResponse(404, ERR_404_MEMBER_NOT_FOUND)
        if member.role == Role.OWNER and not require_role(
            workspace_id, request.user.id, Role.OWNER
        ):
            return StapelErrorResponse(403, ERR_403_FORBIDDEN_WORKSPACE)
        err = _target_rank_check(workspace_id, request.user.id, member.role)
        if err:
            return err
        display_name = self._clean_name(request)
        # One structural result in, one keyed refusal out: profiles' own
        # error.400.display_name_* keys pass through verbatim, and the two
        # 503s are told apart (configuration vs outage) rather than being
        # collapsed into one hint that tells an operator's problem to wait.
        # Under the workspace lock with the actor's mandate (and its reach
        # over the target's current role) read again: a removal or demotion
        # committed since the checks above refuses the edit.
        with transaction.atomic():
            err = _relock_mandate_over(
                workspace_id, request.user, CAPABILITY_MANAGE_PEOPLE, member
            )
            if err:
                return err
            error_key = services.set_profile_display_name(member.user_id, display_name)
        if error_key is not None:
            return StapelErrorResponse(_status_of_error_key(error_key), error_key)
        return self._stored(display_name)


@extend_schema(tags=["Members"])
class InvitationNameView(DisplayNameEditMixin, WorkspaceInvitationActionView):
    """``PATCH <ws>/invitations/<id>/name`` — fix a pending invite's name hint.

    The same correction as :class:`MemberNameView`, one step earlier: the
    invitee has not accepted, so there is no profile of theirs to write and
    the name lives on the invitation as ``display_name_hint`` — the invite
    modal's "Name" field, which ``accept_invitation`` copies onto the
    membership at acceptance. Editing it after the fact is why this endpoint
    exists: before #109's invitation surface the only fix for a typo in an
    invitee's name was to revoke and re-invite, which re-mails the person.

    Only a **pending** invitation is editable, with the same keyed refusals
    revoke gives for each terminal state (``invitation_revoked`` /
    ``already_used`` / ``declined`` / ``expired``): an accepted invitation's
    name is the member's name now — use the member endpoint — and a dead
    invitation is not a thing to relabel. Unknown and cross-workspace ids
    collapse into one identical 404 (inherited resolution).

    The value is still held to stapel-profiles' name canon even though the
    column being written is local: this hint becomes a displayed name, and
    the two endpoints must not disagree about what a name may contain.
    """

    capability = CAPABILITY_MANAGE_PEOPLE
    request_serializer_class = DisplayNameUpdateRequestSerializer
    response_serializer_class = DisplayNameResponseSerializer

    @extend_schema(
        request=DisplayNameUpdateRequestSerializer,
        responses={200: DisplayNameResponseSerializer},
    )
    def patch(self, request, workspace_id, invitation_id):  # noqa: R007
        _ws, inv, err = self._resolve(request, workspace_id, invitation_id)
        if err:
            return err
        err = _invitation_state_error(inv)
        if err:
            return err
        display_name = self._clean_name(request)
        # `display_name_hint` is blank=True with default="" and no null=True
        # — a cleared hint is stored as "", never None, mirroring what
        # `create_invitation` stores for an invite sent without a name.
        with transaction.atomic():
            err = _relock_mandate(workspace_id, request.user, self.capability)
            if err:
                return err
            inv.display_name_hint = display_name
            inv.save(update_fields=["display_name_hint"])
        return self._stored(display_name)


@extend_schema(tags=["Workspaces"])
class RoleListView(SerializerSeamsMixin, APIView):
    """The effective role registry — metadata for frontends (spec §A2).

    Lets a RoleSelect stop hardcoding the builtin four: builtin roles plus
    the deployment's ``STAPEL_WORKSPACES["ROLES"]`` overlay, capability
    strings verbatim (wildcards included), ordered by descending rank.
    """

    permission_classes = [permissions.IsAuthenticated]
    # Deployment metadata, not anybody's data: the same role registry for
    # every caller, derived from BUILTIN_ROLES + STAPEL_WORKSPACES["ROLES"].
    # A guest reading it learns nothing a registered user could not, and
    # closing it would protect nothing while risking a frontend that fetches
    # the registry before it knows who is looking.
    stapel_anonymous_access = ANONYMOUS_ALLOWED
    response_serializer_class = RoleListResponseSerializer

    @extend_schema(responses={200: RoleListResponseSerializer})
    def get(self, request):  # noqa: R007
        roles = [
            RoleResponse(
                role=name,
                rank=entry.get("rank"),
                capabilities=list(entry.get("capabilities", [])),
                builtin=name in BUILTIN_ROLES,
            )
            for name, entry in effective_roles().items()
        ]
        roles.sort(key=lambda r: (-r.rank, r.role))
        return StapelResponse(
            self.get_response_serializer_class()(
                RoleListResponse(
                    roles=roles, capability_levels=effective_capability_levels()
                )
            )
        )


@extend_schema(tags=["Members"])
class InvitationAcceptView(BillingSeamMixin, SerializerSeamsMixin, APIView):
    permission_classes = [permissions.IsAuthenticated]
    # Gated in the body by the email match: an invitation is personal, and the
    # caller's address must equal the invited one. An anonymous account has no
    # email at all (verifying one is exactly the act that flips
    # `is_anonymous` off), so it can never match — a guest gets the same 404
    # any other wrong account gets, which is also the answer that leaks least.
    stapel_anonymous_access = ANONYMOUS_DENIED
    request_serializer_class = InvitationAcceptRequestSerializer
    response_serializer_class = MemberResponseSerializer

    @extend_schema(
        request=InvitationAcceptRequestSerializer,
        responses={200: MemberResponseSerializer},
    )
    def post(self, request):  # noqa: R007
        ser = self.get_request_serializer_class()(data=request.data)
        ser.is_valid(raise_exception=True)
        token = ser.validated_data.token
        inv = WorkspaceInvitation.objects.filter(token=token).first()
        if not inv:
            return StapelErrorResponse(404, ERR_404_INVITATION_NOT_FOUND)
        err = _invitation_state_error(inv)
        if err:
            return err
        # Invitations are personal: any token holder must not be able to
        # join with the invited role under a different account. Email
        # anchor: the account's address; phone anchor: its VERIFIED phone.
        if not services.invitation_addressed_to(inv, request.user, by_token=True):
            return StapelErrorResponse(404, ERR_404_INVITATION_NOT_FOUND)
        if inv.workspace.deleted_at:
            return StapelErrorResponse(404, ERR_404_INVITATION_NOT_FOUND)
        return _accept_invitation_response(self, request, inv)


def _hook_refused_response(refusal):
    """The host's own error for a refused hook (see ``hooks.HookRefused``)."""
    status_code = refusal.status if 400 <= int(refusal.status) < 500 else 400
    return StapelErrorResponse(status_code, refusal.error_key, params=refusal.params or None)


def _accept_invitation_response(view, request, inv):
    """Accept *inv* for the caller and answer like ``InvitationAcceptView``.

    Shared by the token path and the by-id path (``me/invitations/<id>/
    accept``); the caller has already proved the invitation names them.
    """
    try:
        member = services.accept_invitation(invitation=inv, user=request.user)
    except HookRefused as refusal:
        return _hook_refused_response(refusal)
    except entitlements.EntitlementDenied as denied:
        # Entitlement seam (spec §D2): the plan ceiling is re-checked on
        # accept — the org's plan may have changed since the invite.
        return StapelErrorResponse(
            402,
            ERR_402_MEMBER_LIMIT_REACHED,
            params={
                "limit": denied.result.limit
                if denied.result.limit is not None
                else 0
            },
        )
    except services.ProvisionError as failure:
        # The org configured first-login policies (#90) and auth
        # refused to raise them structurally. The membership rolled
        # back with the transaction: an org that demands a step before
        # admission does not get a member who skipped it.
        return StapelErrorResponse(
            _status_of_error_key(failure.error_key), failure.error_key
        )
    except (FunctionNotRegistered, FunctionRouteNotConfigured):
        # Same seam, wiring half: auth is not reachable, so the
        # configured precondition cannot be applied. Honest 503 — this
        # seam never degrades to allow. Only orgs that configured
        # policies can reach here; everyone else never calls auth on
        # this path at all.
        return StapelErrorResponse(503, ERR_503_AUTH_UNAVAILABLE)
    except ValueError:
        return StapelErrorResponse(400, ERR_400_INVITATION_ALREADY_USED)
    return StapelResponse(
        view.get_response_serializer_class()(
            _member_to_dto(
                member, _member_display_names([member]).get(str(member.user_id)),
                viewer_id=request.user.id,
            )
        )
    )


@extend_schema(tags=["Members"])
class InvitationPreviewView(TokenPathNoLogMixin, SerializerSeamsMixin, APIView):
    """Public invitation preview — what the /invite/{token} page renders.

    AllowAny by design (org-program spec §B2): the invitee has no session
    yet; the token in the URL is the bearer secret. The response leaks
    nothing harvestable — the email is masked, and ``status`` /
    ``email_registered`` are exactly what the frontend flow machine needs
    to route (login vs claim vs terminal-state screen). Throttled as an
    enumeration backstop. The token is never logged.
    """

    permission_classes = [permissions.AllowAny]
    throttle_classes = [InvitationThrottle]
    throttle_scope = "workspace-invitation"
    response_serializer_class = InvitationPreviewResponseSerializer

    @extend_schema(responses={200: InvitationPreviewResponseSerializer})
    def get(self, request, token):  # noqa: R007
        inv = (
            WorkspaceInvitation.objects.select_related("workspace")
            .filter(token=token)
            .first()
        )
        if not inv or inv.workspace.deleted_at:
            return StapelErrorResponse(404, ERR_404_INVITATION_NOT_FOUND)
        return StapelResponse(
            self.get_response_serializer_class()(
                InvitationPreviewResponse(
                    workspace_name=inv.workspace.name,
                    role=inv.role,
                    email_masked=_mask_email(inv.email) if inv.email else "",
                    status=inv.status,
                    email_registered=bool(inv.email) and _email_registered(inv.email),
                    expires_at=inv.expires_at.isoformat(),
                    anchor=inv.anchor,
                    phone_masked=mask_phone(inv.phone),
                    payload=inv.payload or {},
                )
            )
        )


@extend_schema(tags=["Members"])
class InvitationDeclineView(TokenPathNoLogMixin, SerializerSeamsMixin, APIView):
    """Decline an invitation — the invitee's terminal "no" (spec §B2).

    AllowAny, on the token, exactly like preview and claim — and this is a
    CHANGE from the original authenticated-only rule, made because that rule
    made the common "no" impossible to say.

    Saying no used to require an account. The invitee who has none is the
    majority case on this path (that is why ``claim`` exists at all), so
    declining meant first creating the very account the person was declining
    to create: the flow asked for the commitment before the decision, and
    the refusal left a live, empty account behind it. Verified on the stand.

    The token is the proof, and it is the same proof the module already
    accepts elsewhere for strictly more: ``claim`` takes this token from an
    anonymous caller and mints a LOGIN GRANT for the invited mailbox.
    Anything a token holder could do by declining, they could already do —
    and more — by claiming. What the token cannot do is act as somebody
    else: a request that arrives WITH a session naming an address must still
    be the invited address, so a signed-in person cannot resolve an
    invitation belonging to someone else. That check is unchanged.

    A session with no address at all (a guest session — this product mints
    them at meeting doors) is treated as the anonymous case rather than as a
    mismatched account: it names nobody, so it can neither prove nor
    disprove ownership, and the token stands on its own. Before this it was
    refused outright by ``ANONYMOUS_DENIED``, which is how a guest who was
    also an invitee could not decline at all.

    Decline ≠ revoke — both states stay distinguishable in the preview
    ``status``. Throttled and token-never-logged like its AllowAny siblings.
    """

    permission_classes = [permissions.AllowAny]
    throttle_classes = [InvitationThrottle]
    throttle_scope = "workspace-invitation"

    @extend_schema(request=None, responses={204: None})
    def post(self, request, token):  # noqa: R007
        inv = (
            WorkspaceInvitation.objects.select_related("workspace")
            .filter(token=token)
            .first()
        )
        if not inv:
            return StapelErrorResponse(404, ERR_404_INVITATION_NOT_FOUND)
        err = _invitation_state_error(inv)
        if err:
            return err
        if inv.workspace.deleted_at:
            return StapelErrorResponse(404, ERR_404_INVITATION_NOT_FOUND)
        # A session that NAMES an address must be the invited one —
        # invitations stay personal against anyone already signed in. A
        # request with no session, or one whose session names no address at
        # all, rests on the token instead and is recorded with no actor.
        actor = request.user if request.user.is_authenticated else None
        if inv.phone:
            # Phone anchor: only a VERIFIED phone names anybody.
            actor_address = verified_phone_of(actor) if actor else None
            invited_address = inv.phone
        else:
            actor_address = (getattr(actor, "email", "") or "").lower()
            invited_address = inv.email.lower()
        if actor_address and actor_address != invited_address:
            return StapelErrorResponse(404, ERR_404_INVITATION_NOT_FOUND)
        if not actor_address:
            actor = None
        try:
            services.decline_invitation(invitation=inv, user=actor)
        except ValueError:
            # Raced its own state transition between the checks and the
            # locked update — the token was consumed either way.
            return StapelErrorResponse(400, ERR_400_INVITATION_ALREADY_USED)
        return StapelResponse(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Members"])
class InvitationClaimView(TokenPathNoLogMixin, SerializerSeamsMixin, APIView):
    """Mint a login grant for a not-yet-registered invitee (spec §B2-B3).

    AllowAny — the whole point is that no account exists yet. Only valid
    for ``email_registered == false``: an existing account gets 409 and the
    frontend switches to login. The grant comes from auth's
    ``auth.issue_login_grant`` comm Function (``create_if_missing`` — the
    verified account materializes on exchange); if that Function is not
    wired, the answer is an honest 503 — an invite flow without auth is
    meaningless, so this seam never degrades to allow. The invitation is
    NOT consumed here: accept stays a separate, deliberate step after
    setup. Neither the invite token nor the grant token is ever logged.

    ONE live grant at a time (WORK-03): while the previous grant is inside
    its TTL this answers 429 ``error.429.invitation_grant_pending`` with a
    ``Retry-After``, so a leaked invite link cannot be replayed into an
    endless supply of sign-in credentials for the invited mailbox.
    """

    permission_classes = [permissions.AllowAny]
    throttle_classes = [InvitationThrottle]
    throttle_scope = "workspace-invitation"
    response_serializer_class = InvitationClaimResponseSerializer

    @extend_schema(request=None, responses={200: InvitationClaimResponseSerializer})
    def post(self, request, token):  # noqa: R007
        inv = (
            WorkspaceInvitation.objects.select_related("workspace")
            .filter(token=token)
            .first()
        )
        if not inv or inv.workspace.deleted_at:
            return StapelErrorResponse(404, ERR_404_INVITATION_NOT_FOUND)
        err = _invitation_state_error(inv)
        if err:
            return err
        if inv.phone:
            # Auth's login grant is bound to an email. A phone invitation is
            # taken up by signing in with that phone (OTP), then accepting.
            return StapelErrorResponse(409, ERR_409_INVITATION_REQUIRES_PHONE_SIGN_IN)
        if _email_registered(inv.email):
            return StapelErrorResponse(409, ERR_409_EMAIL_ALREADY_REGISTERED)
        language = parse_accept_language(
            request.META.get("HTTP_ACCEPT_LANGUAGE", "")
        )
        try:
            grant_token = services.issue_invitation_login_grant(
                invitation=inv, language=language
            )
        except services.LoginGrantAlreadyIssued as live:
            # One live grant per invitation (WORK-03): the link already
            # minted is still valid, and the invitee is told when they may
            # ask for another.
            resp = StapelErrorResponse(
                429,
                ERR_429_INVITATION_GRANT_PENDING,
                params={"retry_after": live.retry_after},
            )
            resp["Retry-After"] = str(live.retry_after)
            return resp
        except (FunctionNotRegistered, FunctionRouteNotConfigured):
            return StapelErrorResponse(503, ERR_503_AUTH_UNAVAILABLE)
        return StapelResponse(
            self.get_response_serializer_class()(
                InvitationClaimResponse(grant_token=grant_token)
            )
        )


@extend_schema(tags=["Internal"])
class InternalMembershipView(SerializerSeamsMixin, APIView):
    """Allow other services to check membership/role via X-API-KEY."""

    permission_classes = [IsServiceRequest | IsStaffUser]
    response_serializer_class = InternalMembershipResponseSerializer

    @extend_schema(responses={200: InternalMembershipResponseSerializer})
    def get(self, request, workspace_id, user_id):  # noqa: R007
        # Only accepted, non-suspended memberships count — a suspended
        # member must read as not-a-member to authorization consumers
        # (suspension closes access to the org entirely, spec §C3) — and
        # the same is true of a member whose MFA the workspace requires and
        # nobody has confirmed, which is why this goes through the
        # admission seam rather than round it (WORK-01).
        member = get_membership(workspace_id, user_id)
        if not member:
            # The not-a-member verdict carries the switch too: every
            # per-(workspace, user) answer has `connectors_allowed` at its
            # top level, so a consumer can treat its absence as no verdict.
            response = StapelErrorResponse(404, ERR_404_MEMBER_NOT_FOUND)
            response.data["connectors_allowed"] = services.connectors_allowed_for(
                workspace_id
            )
            return response
        return StapelResponse(
            self.get_response_serializer_class()(_internal_member_to_dto(member))
        )


@extend_schema(tags=["Internal"])
class InternalPersonalWorkspaceView(APIView):
    """Get-or-create the personal workspace for a given user_id."""

    permission_classes = [IsServiceRequest | IsStaffUser]

    @extend_schema(
        request=None,
        responses={
            200: InternalPersonalWorkspaceResponseSerializer,
            404: StapelErrorSerializer,
        },
    )
    def post(self, request, user_id):  # noqa: R007
        from django.contrib.auth import get_user_model

        User = get_user_model()

        try:
            user = User.objects.get(pk=user_id)
        except User.DoesNotExist:
            return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        ws = services.ensure_personal_workspace(user)
        return StapelResponse({"workspace_id": str(ws.id)}, status=status.HTTP_200_OK)  # noqa: R006


class InstanceShapeView(APIView):
    """How this instance is deployed — public, before any authorization.

    The ``STREET_LANDING_MODE`` axis has existed since 2026-08-03 but lived
    only in backend config, exposing nothing — a client couldn't tell a
    closed deployment from a public cloud one, and rendered the same screen
    to someone with a workspace and someone who can never have one.

    Deliberately open to anonymous callers, no exceptions: this response is
    read by exactly the person who is no longer anyone to the workspace —
    kicked out or left on their own. Requiring auth here would lock out its
    only audience. Nothing secret in the response: it's the deployment
    shape, already visible from whether the instance allows registration.
    """

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    @extend_schema(
        tags=["Workspaces"],
        description=(
            "Instance shape: how a street signup lands (personal | none) and "
            "whether self-serve registration is open. Public, unauthenticated "
            "— the screen a kicked/left member sees depends on it."
        ),
        responses={200: InstanceShapeResponseSerializer},
    )
    def get(self, request):  # noqa: R007
        from .dto import InstanceShapeResponse

        from .conf import workspaces_settings

        landing = workspaces_settings.STREET_LANDING_MODE or "personal"
        return StapelResponse(
            InstanceShapeResponseSerializer(
                InstanceShapeResponse(
                    landing=landing,
                    # A closed deployment has no self-serve signup — entry is
                    # by invitation only. Same decision, named from both
                    # sides; the client needs both fields.
                    registration_open=(landing != "none"),
                )
            )
        )


class AuditPagination(InvitationPagination):
    """Anchor pagination for the audit list.

    Same shape and the same reason as the invitation list: an admin paging
    through history while new lines are still being appended must not have
    rows slip under an offset window.
    """


@extend_schema(tags=["Members"])
class WorkspaceAuditView(SerializerSeamsMixin, APIView):
    """``GET <workspace_id>/audit`` — the workspace's membership history.

    THE QUESTION THIS ANSWERS is "who let this person in, who took them out,
    and when" — which nothing in this module could answer before. Half the
    transitions the owner listed emit no comm event at all (an invitation
    created, an invitation accepted, an account born from one), and the ones
    that do emit are fire-and-forget notifications to other services: nothing
    keeps them, so there was no record to ask.

    GATED ON ``members.view``, not on a new capability of its own. An audit of
    who is in the workspace is the same class of fact as the member list —
    every role that may see who is in the room may see how they got there. A
    separate mandate would mean a deployment could grant one without the
    other, which describes no real product.

    Read-only by construction: this view has no write method, and the model
    has no update or delete path.
    """

    permission_classes = [permissions.IsAuthenticated]
    # A guest holds no membership, so `_capability_check` answers the same
    # keyed 403 as everywhere else in this module.
    stapel_anonymous_access = ANONYMOUS_DENIED
    # Declared, not merely used: drf-spectacular reads this to wrap the
    # response schema in the anchor-pagination envelope. Without it the
    # contract advertised a bare array while the endpoint returned
    # `{items, has_next, next_anchor}` — a generated client would have been
    # typed against a shape the server never sends.
    pagination_class = AuditPagination
    response_serializer_class = AuditEventResponseSerializer

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "action",
                str,
                description=(
                    "Narrow to one action (models.AuditAction). An unknown "
                    "value matches nothing rather than being ignored — a "
                    "filter that silently does not apply is worse than an "
                    "empty page."
                ),
            ),
            OpenApiParameter(
                "user_id",
                str,
                description="Narrow to one person's history (as the SUBJECT).",
            ),
        ],
        responses={200: AuditEventResponseSerializer(many=True)},
    )
    def get(self, request, workspace_id):  # noqa: R007
        ws = Workspace.objects.filter(id=workspace_id, deleted_at__isnull=True).first()
        if not ws:
            return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        membership = get_membership(ws.id, request.user.id, include_suspended=True)
        err = _capability_check(membership, "members.view")
        if err:
            return err

        # The history lives in the core event store (see audit.py), read
        # through the store's anchor adapter — which speaks this endpoint's
        # released wire contract, so the storage change is invisible on the
        # wire: same envelope, same anchors, same items.
        action = (request.query_params.get("action") or "").strip()
        subject_id = None
        empty = False
        subject = (request.query_params.get("user_id") or "").strip()
        if subject:
            try:
                subject_id = UUID(subject)
            except (TypeError, ValueError):
                # A malformed id matches nobody. Ignoring the filter would
                # hand back the WHOLE history under a request that asked for
                # one person's — the loudest possible wrong answer.
                empty = True
        limit = AuditPagination()._get_limit(request)
        try:
            page = (
                None
                if empty
                else audit.history_page(
                    ws.id,
                    action=action,
                    subject_id=subject_id,
                    anchor=(request.query_params.get("anchor") or "").strip() or None,
                    direction=request.query_params.get("direction", "next"),
                    limit=limit,
                )
            )
        except ValueError:
            # A garbage anchor gets the same treatment as the malformed user
            # filter above: match nothing. Restarting from page one would
            # silently hand back rows the caller already walked past.
            page = None

        events = page.events if page else []
        payloads = [e.payload for e in events]
        # ONE profiles call for every person named on the page, actors and
        # subjects together — the same batch shape the member list uses.
        names = services._fetch_profile_display_names(
            [p["actor_id"] for p in payloads if p.get("actor_id")]
            + [p["subject_id"] for p in payloads if p.get("subject_id")]
        )
        dtos = [
            AuditEventResponse(
                id=UUID(p["id"]),
                action=p["action"],
                actor_id=UUID(p["actor_id"]) if p.get("actor_id") else None,
                actor_display_name=names.get(p.get("actor_id"), "") if p.get("actor_id") else "",
                subject_id=UUID(p["subject_id"]) if p.get("subject_id") else None,
                subject_display_name=(
                    names.get(p.get("subject_id"), "") if p.get("subject_id") else ""
                ),
                subject_email=p.get("subject_email", ""),
                role=p.get("role", ""),
                metadata=p.get("metadata") or {},
                created_at=e.ts.isoformat(),
            )
            for e, p in zip(events, payloads)
        ]
        items = self.get_response_serializer_class()(dtos, many=True).data
        # The exact AnchorPagination envelope, hand-assembled: the paginator
        # class above still DECLARES the schema, the adapter now produces the
        # values (its flags follow the same contract).
        return Response(
            {
                "items": items,
                "next_anchor": page.next_anchor if page else None,
                "prev_anchor": page.prev_anchor if page else None,
                "has_next": page.has_next if page else False,
                "has_prev": page.has_prev if page else False,
                "count": len(items),
            }
        )


# ---------------------------------------------------------------------------
# Membership entry (0.41): join code, join requests, access state, the
# caller's own invitations.
# ---------------------------------------------------------------------------


class JoinCodeThrottle(ScopedRateThrottle):
    """Per-account rate for the join-code lookup and the request submit.

    A join code is typed by hand, so it is short; the throttle is what makes
    guessing one cost more than asking for it. The rate is the module's
    (``STAPEL_WORKSPACES["JOIN_CODE_THROTTLE"]``), like ``InvitationThrottle``.
    """

    scope = "workspace-join-code"

    def get_rate(self):
        from .conf import workspaces_settings

        return workspaces_settings.JOIN_CODE_THROTTLE


def _iso(value):
    return value.isoformat() if value else None


def _is_guest_session(user) -> bool:
    """An anonymous (guest) session: authenticated, names nobody."""
    return bool(getattr(user, "is_anonymous", False))


def _join_request_to_dto(jr, display_name=None) -> JoinRequestResponse:
    return JoinRequestResponse(
        id=jr.pk,
        workspace_id=jr.workspace_id,
        workspace_name=jr.workspace.name,
        user_id=jr.user_id,
        status=str(jr.status),
        payload=jr.payload or {},
        created_at=jr.created_at.isoformat(),
        display_name=display_name,
        role=jr.role or "",
        reason=jr.reason or "",
        decided_by_id=jr.decided_by_id,
        decided_at=_iso(jr.decided_at),
    )


def _workspace_or_404(workspace_id):
    ws = Workspace.objects.filter(id=workspace_id, deleted_at__isnull=True).first()
    return ws, (None if ws else StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND))


def _access_entry(entry: dict) -> AccessStateResponse:
    return AccessStateResponse(
        workspace_id=entry["workspace_id"],
        workspace_name=entry["workspace_name"],
        state=entry["state"],
        since=_iso(entry.get("since")),
        invitation_id=entry.get("invitation_id"),
        join_request_id=entry.get("join_request_id"),
    )


class _JoinCodeBase(SerializerSeamsMixin, APIView):
    permission_classes = [permissions.IsAuthenticated]
    stapel_anonymous_access = ANONYMOUS_DENIED
    response_serializer_class = JoinCodeResponseSerializer
    capability = "members.join_code.manage"

    def _resolve(self, request, workspace_id):
        ws, err = _workspace_or_404(workspace_id)
        if err:
            return None, err
        err = _capability_check(
            get_membership(ws.id, request.user.id, include_suspended=True),
            self.capability,
        )
        return (None, err) if err else (ws, None)


@extend_schema(tags=["Join requests"])
class JoinCodeView(_JoinCodeBase):
    """The workspace's join code: read it, or turn joining by code off.

    Gated on ``members.join_code.manage``. ``POST .../join-code/rotate``
    mints a new one (and turns joining by code on).
    """

    @extend_schema(responses={200: JoinCodeResponseSerializer})
    def get(self, request, workspace_id):  # noqa: R007
        ws, err = self._resolve(request, workspace_id)
        if err:
            return err
        return StapelResponse(
            self.get_response_serializer_class()(JoinCodeResponse(join_code=ws.join_code))
        )

    @extend_schema(request=None, responses={204: None})
    def delete(self, request, workspace_id):  # noqa: R007
        ws, err = self._resolve(request, workspace_id)
        if err:
            return err
        try:
            services.disable_join_code(
                workspace=ws, actor=request.user, reverify_actor=True
            )
        except services.ActorMandateLost as lost:
            return _mandate_lost(lost)
        except Workspace.DoesNotExist:
            return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        return StapelResponse(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Join requests"])
class JoinCodeRotateView(_JoinCodeBase):
    """Mint a new join code; the previous one stops working at once."""

    @extend_schema(request=None, responses={200: JoinCodeResponseSerializer})
    def post(self, request, workspace_id):  # noqa: R007
        ws, err = self._resolve(request, workspace_id)
        if err:
            return err
        try:
            code = services.rotate_join_code(
                workspace=ws, actor=request.user, reverify_actor=True
            )
        except services.ActorMandateLost as lost:
            return _mandate_lost(lost)
        except Workspace.DoesNotExist:
            return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        return StapelResponse(
            self.get_response_serializer_class()(JoinCodeResponse(join_code=code))
        )


@extend_schema(tags=["Join requests"])
class JoinCodeLookupView(SerializerSeamsMixin, APIView):
    """What a join code leads to: the workspace's id and name, nothing else.

    No members, no settings, no owner: the code is something people pass
    around, so its answer is what a stranger may know. Throttled per
    account (``JOIN_CODE_THROTTLE``); an unknown code and a disabled one
    are the same 404. Signed-in accounts only — a guest session cannot file
    the request this lookup leads to.
    """

    permission_classes = [permissions.IsAuthenticated]
    stapel_anonymous_access = ANONYMOUS_DENIED
    throttle_classes = [JoinCodeThrottle]
    throttle_scope = "workspace-join-code"
    response_serializer_class = JoinCodeLookupResponseSerializer

    @extend_schema(responses={200: JoinCodeLookupResponseSerializer})
    def get(self, request, code):  # noqa: R007
        if _is_guest_session(request.user):
            return StapelErrorResponse(404, ERR_404_JOIN_CODE_NOT_FOUND)
        ws = services.workspace_by_join_code(code)
        if ws is None:
            return StapelErrorResponse(404, ERR_404_JOIN_CODE_NOT_FOUND)
        entries = services.access_states(request.user, workspace_id=ws.id)
        return StapelResponse(
            self.get_response_serializer_class()(
                JoinCodeLookupResponse(
                    workspace_id=ws.id,
                    workspace_name=ws.name,
                    access=entries[0]["state"] if entries else services.ACCESS_GUEST,
                )
            )
        )


@extend_schema(tags=["Join requests"])
class JoinRequestCreateView(SerializerSeamsMixin, APIView):
    """File a join request with a workspace's join code.

    201 with the new request; 200 with the existing one when the same
    request is already pending (a retried submit); 409
    ``join_request_pending`` when a different one is; 400
    ``already_workspace_member`` for a member. The host validator's refusal
    answers with the host's own error key.
    """

    permission_classes = [permissions.IsAuthenticated]
    stapel_anonymous_access = ANONYMOUS_DENIED
    throttle_classes = [JoinCodeThrottle]
    throttle_scope = "workspace-join-code"
    request_serializer_class = JoinRequestCreateRequestSerializer
    response_serializer_class = JoinRequestResponseSerializer

    @extend_schema(
        request=JoinRequestCreateRequestSerializer,
        responses={201: JoinRequestResponseSerializer, 200: JoinRequestResponseSerializer},
    )
    def post(self, request):  # noqa: R007
        ser = self.get_request_serializer_class()(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        if _is_guest_session(request.user):
            return StapelErrorResponse(404, ERR_404_JOIN_CODE_NOT_FOUND)
        ws = services.workspace_by_join_code(data.join_code)
        if ws is None:
            return StapelErrorResponse(404, ERR_404_JOIN_CODE_NOT_FOUND)
        try:
            jr, created = services.submit_join_request(
                workspace=ws, user=request.user, payload=data.payload
            )
        except services.AlreadyMember:
            return StapelErrorResponse(400, ERR_400_ALREADY_MEMBER)
        except services.JoinRequestPending as pending:
            return StapelErrorResponse(
                409,
                ERR_409_JOIN_REQUEST_PENDING,
                params={"join_request_id": str(pending.join_request.pk)},
            )
        except HookRefused as refusal:
            return _hook_refused_response(refusal)
        except PayloadTooLarge:
            from .conf import payload_max_bytes

            return StapelErrorResponse(
                400, ERR_400_PAYLOAD_TOO_LARGE, params={"limit": payload_max_bytes()}
            )
        return StapelResponse(
            self.get_response_serializer_class()(_join_request_to_dto(jr)),
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


@extend_schema(tags=["Join requests"])
class MyJoinRequestListView(SerializerSeamsMixin, APIView):
    """The caller's own join requests, newest first, every status."""

    permission_classes = [permissions.IsAuthenticated]
    # Answers an empty list to a guest session: the truth, not a 403.
    stapel_anonymous_access = ANONYMOUS_ALLOWED
    response_serializer_class = JoinRequestResponseSerializer

    @extend_schema(responses={200: JoinRequestResponseSerializer(many=True)})
    def get(self, request):  # noqa: R007
        rows = (
            JoinRequest.objects.filter(
                user=request.user, workspace__deleted_at__isnull=True
            )
            .select_related("workspace")
            .order_by("-created_at")[:100]
        )
        response_cls = self.get_response_serializer_class()
        return StapelResponse([response_cls(_join_request_to_dto(jr)).data for jr in rows])


class _MyJoinRequestMixin:
    def _mine(self, request, join_request_id):
        jr = (
            JoinRequest.objects.select_related("workspace")
            .filter(
                pk=join_request_id,
                user=request.user,
                workspace__deleted_at__isnull=True,
            )
            .first()
        )
        if jr is None:
            return None, StapelErrorResponse(404, ERR_404_JOIN_REQUEST_NOT_FOUND)
        return jr, None


@extend_schema(tags=["Join requests"])
class MyJoinRequestDetailView(_MyJoinRequestMixin, SerializerSeamsMixin, APIView):
    """One of the caller's own join requests (its current status)."""

    permission_classes = [permissions.IsAuthenticated]
    stapel_anonymous_access = ANONYMOUS_ALLOWED
    response_serializer_class = JoinRequestResponseSerializer

    @extend_schema(responses={200: JoinRequestResponseSerializer})
    def get(self, request, join_request_id):  # noqa: R007
        jr, err = self._mine(request, join_request_id)
        if err:
            return err
        return StapelResponse(self.get_response_serializer_class()(_join_request_to_dto(jr)))


@extend_schema(tags=["Join requests"])
class MyJoinRequestCancelView(_MyJoinRequestMixin, SerializerSeamsMixin, APIView):
    """Withdraw the caller's own pending join request."""

    permission_classes = [permissions.IsAuthenticated]
    stapel_anonymous_access = ANONYMOUS_ALLOWED
    response_serializer_class = JoinRequestResponseSerializer

    @extend_schema(request=None, responses={200: JoinRequestResponseSerializer})
    def post(self, request, join_request_id):  # noqa: R007
        jr, err = self._mine(request, join_request_id)
        if err:
            return err
        try:
            jr = services.cancel_join_request(join_request=jr, user=request.user)
        except services.JoinRequestNotPending:
            return StapelErrorResponse(409, ERR_409_JOIN_REQUEST_NOT_PENDING)
        return StapelResponse(self.get_response_serializer_class()(_join_request_to_dto(jr)))


class JoinRequestPagination(InvitationPagination):
    """Anchor pagination over ``created_at``, newest first (as invitations)."""


#: ``status`` filter of the admin list → which rows.
JOIN_REQUEST_LIST_FILTERS = {
    "pending": lambda qs: qs.pending(),
    "approved": lambda qs: qs.filter(status=JoinRequestStatus.APPROVED),
    "declined": lambda qs: qs.filter(status=JoinRequestStatus.DECLINED),
    "cancelled": lambda qs: qs.filter(status=JoinRequestStatus.CANCELLED),
    "all": lambda qs: qs,
}


@extend_schema(tags=["Join requests"])
class WorkspaceJoinRequestListView(SerializerSeamsMixin, APIView):
    """The workspace's join requests, for whoever decides them.

    Gated on ``members.requests.decide``. ``?status=`` defaults to
    ``pending``. Each row carries the requester's name (stapel-profiles)
    and the host payload as filed.
    """

    permission_classes = [permissions.IsAuthenticated]
    stapel_anonymous_access = ANONYMOUS_DENIED
    pagination_class = JoinRequestPagination
    response_serializer_class = JoinRequestResponseSerializer

    @extend_schema(
        responses={200: JoinRequestResponseSerializer(many=True)},
        parameters=[
            OpenApiParameter(
                name="status",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                enum=sorted(JOIN_REQUEST_LIST_FILTERS),
                description="Which requests to return; `pending` by default.",
            ),
        ],
    )
    def get(self, request, workspace_id):  # noqa: R007
        ws, err = _workspace_or_404(workspace_id)
        if err:
            return err
        err = _capability_check(
            get_membership(ws.id, request.user.id, include_suspended=True),
            "members.requests.decide",
        )
        if err:
            return err
        wanted = (request.query_params.get("status") or "pending").strip()
        predicate = JOIN_REQUEST_LIST_FILTERS.get(wanted)
        if predicate is None:
            return StapelErrorResponse(
                400, "error.400.field.invalid_choice", params={"field": "status"}
            )
        rows = predicate(ws.join_requests.select_related("workspace"))
        paginator = self.pagination_class()
        page = list(paginator.paginate_queryset(rows, request))
        names = services._fetch_profile_display_names(jr.user_id for jr in page)
        response_cls = self.get_response_serializer_class()
        items = [
            response_cls(_join_request_to_dto(jr, names.get(str(jr.user_id)))).data
            for jr in page
        ]
        return paginator.get_paginated_response(items)


class _WorkspaceJoinRequestActionView(BillingSeamMixin, SerializerSeamsMixin, APIView):
    """Shared resolution: one 404 for an unknown id and a foreign one."""

    permission_classes = [permissions.IsAuthenticated]
    stapel_anonymous_access = ANONYMOUS_DENIED
    response_serializer_class = JoinRequestResponseSerializer

    def _resolve(self, request, workspace_id, join_request_id):
        ws, err = _workspace_or_404(workspace_id)
        if err:
            return None, None, err
        membership = get_membership(ws.id, request.user.id, include_suspended=True)
        err = _capability_check(membership, "members.requests.decide")
        if err:
            return None, None, err
        jr = (
            JoinRequest.objects.select_related("workspace")
            .filter(pk=join_request_id, workspace_id=ws.id)
            .first()
        )
        if jr is None:
            return None, None, StapelErrorResponse(404, ERR_404_JOIN_REQUEST_NOT_FOUND)
        return membership, jr, None


@extend_schema(tags=["Join requests"])
class JoinRequestApproveView(_WorkspaceJoinRequestActionView):
    """Approve: membership + host hook + decision in one transaction.

    ``role`` defaults to ``JOIN_REQUEST_DEFAULT_ROLE`` and is held to the
    approver's rank like an invitation's. A request already decided answers
    409 ``join_request_not_pending`` — approving twice joins nobody twice.
    """

    request_serializer_class = JoinRequestApproveRequestSerializer

    @extend_schema(
        request=JoinRequestApproveRequestSerializer,
        responses={200: JoinRequestResponseSerializer},
    )
    def post(self, request, workspace_id, join_request_id):  # noqa: R007
        from .conf import workspaces_settings

        membership, jr, err = self._resolve(request, workspace_id, join_request_id)
        if err:
            return err
        ser = self.get_request_serializer_class()(data=request.data or {})
        ser.is_valid(raise_exception=True)
        role = getattr(ser.validated_data, "role", None) or str(
            workspaces_settings.JOIN_REQUEST_DEFAULT_ROLE or Role.MEMBER
        )
        if role == Role.OWNER or role not in effective_roles():
            return StapelErrorResponse(400, "error.400.invalid_role")
        err = _rank_check(membership.role, role)
        if err:
            return err
        try:
            jr, _member = services.approve_join_request(
                join_request=jr, actor=request.user, role=role, reverify_actor=True
            )
        except services.ActorMandateLost as lost:
            return _mandate_lost(lost)
        except services.JoinRequestNotPending:
            return StapelErrorResponse(409, ERR_409_JOIN_REQUEST_NOT_PENDING)
        except HookRefused as refusal:
            return _hook_refused_response(refusal)
        except entitlements.EntitlementDenied as denied:
            limit = denied.result.limit
            return StapelErrorResponse(
                402,
                ERR_402_MEMBER_LIMIT_REACHED,
                params={"limit": limit if limit is not None else 0},
            )
        except services.ProvisionError as failure:
            return StapelErrorResponse(
                _status_of_error_key(failure.error_key), failure.error_key
            )
        except (FunctionNotRegistered, FunctionRouteNotConfigured):
            return StapelErrorResponse(503, ERR_503_AUTH_UNAVAILABLE)
        except ValueError:
            return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
        return StapelResponse(self.get_response_serializer_class()(_join_request_to_dto(jr)))


@extend_schema(tags=["Join requests"])
class JoinRequestDeclineView(_WorkspaceJoinRequestActionView):
    """Decline with an optional reason the requester will see."""

    request_serializer_class = JoinRequestDeclineRequestSerializer

    @extend_schema(
        request=JoinRequestDeclineRequestSerializer,
        responses={200: JoinRequestResponseSerializer},
    )
    def post(self, request, workspace_id, join_request_id):  # noqa: R007
        _membership, jr, err = self._resolve(request, workspace_id, join_request_id)
        if err:
            return err
        ser = self.get_request_serializer_class()(data=request.data or {})
        ser.is_valid(raise_exception=True)
        try:
            jr = services.decline_join_request(
                join_request=jr,
                actor=request.user,
                reason=getattr(ser.validated_data, "reason", "") or "",
                reverify_actor=True,
            )
        except services.ActorMandateLost as lost:
            return _mandate_lost(lost)
        except services.JoinRequestNotPending:
            return StapelErrorResponse(409, ERR_409_JOIN_REQUEST_NOT_PENDING)
        return StapelResponse(self.get_response_serializer_class()(_join_request_to_dto(jr)))


@extend_schema(tags=["Join requests"])
class AccessView(SerializerSeamsMixin, APIView):
    """The caller's standing per workspace — what a client routes on.

    ``member`` / ``suspended`` / ``invited`` / ``pending`` / ``revoked``,
    one entry per workspace the caller has any standing in; with
    ``?workspace_id=`` exactly one entry (``guest`` when there is none).
    Read live from the database on every call, so a removal shows on the
    next request. Open to guest sessions: their answer is ``is_guest``.
    """

    permission_classes = [permissions.IsAuthenticated]
    stapel_anonymous_access = ANONYMOUS_ALLOWED
    response_serializer_class = AccessResponseSerializer

    @extend_schema(
        responses={200: AccessResponseSerializer},
        parameters=[
            OpenApiParameter(
                name="workspace_id",
                type=str,
                location=OpenApiParameter.QUERY,
                required=False,
                description="Narrow the answer to one workspace (UUID).",
            ),
        ],
    )
    def get(self, request):  # noqa: R007
        raw = (request.query_params.get("workspace_id") or "").strip()
        workspace_id = None
        if raw:
            try:
                workspace_id = UUID(raw)
            except ValueError:
                return StapelErrorResponse(
                    400, "error.400.field.invalid", params={"field": "workspace_id"}
                )
        entries = [_access_entry(e) for e in services.access_states(request.user, workspace_id)]
        if workspace_id is not None and not entries:
            ws = Workspace.objects.filter(id=workspace_id, deleted_at__isnull=True).first()
            if ws is None:
                return StapelErrorResponse(404, ERR_404_WORKSPACE_NOT_FOUND)
            entries = [
                AccessStateResponse(
                    workspace_id=ws.id, workspace_name=ws.name, state=services.ACCESS_GUEST
                )
            ]
        return StapelResponse(
            self.get_response_serializer_class()(
                AccessResponse(is_guest=is_guest(request.user), workspaces=entries)
            )
        )


def _my_invitation_to_dto(inv) -> MyInvitationResponse:
    return MyInvitationResponse(
        id=inv.pk,
        workspace_id=inv.workspace_id,
        workspace_name=inv.workspace.name,
        role=inv.role,
        anchor=inv.anchor,
        expires_at=inv.expires_at.isoformat(),
        payload=inv.payload or {},
    )


@extend_schema(tags=["Members"])
class MyInvitationListView(SerializerSeamsMixin, APIView):
    """Live invitations that name the caller — by email, or by VERIFIED phone.

    What lets an app that was opened without the invitation link still
    show "you are invited": signing in proves the address the link would
    have proved.
    """

    permission_classes = [permissions.IsAuthenticated]
    stapel_anonymous_access = ANONYMOUS_ALLOWED
    response_serializer_class = MyInvitationResponseSerializer

    @extend_schema(responses={200: MyInvitationResponseSerializer(many=True)})
    def get(self, request):  # noqa: R007
        rows = services.invitations_addressed_to(request.user).order_by("-created_at")[:100]
        response_cls = self.get_response_serializer_class()
        return StapelResponse([response_cls(_my_invitation_to_dto(i)).data for i in rows])


@extend_schema(tags=["Members"])
class MyInvitationAcceptView(BillingSeamMixin, SerializerSeamsMixin, APIView):
    """Accept an invitation that names the caller, by its id.

    The same acceptance as ``POST invitations/accept`` with the token; the
    proof is the caller's own verified address instead of the link. An id
    that does not name the caller is the same 404 as an unknown one.
    """

    permission_classes = [permissions.IsAuthenticated]
    stapel_anonymous_access = ANONYMOUS_DENIED
    response_serializer_class = MemberResponseSerializer

    @extend_schema(request=None, responses={200: MemberResponseSerializer})
    def post(self, request, invitation_id):  # noqa: R007
        inv = (
            WorkspaceInvitation.objects.select_related("workspace")
            .filter(pk=invitation_id, workspace__deleted_at__isnull=True)
            .first()
        )
        if inv is None or not services.invitation_addressed_to(inv, request.user):
            return StapelErrorResponse(404, ERR_404_INVITATION_NOT_FOUND)
        err = _invitation_state_error(inv)
        if err:
            return err
        return _accept_invitation_response(self, request, inv)


class WorkspacesCapabilitiesView(APIView):
    """Which workspace surfaces this deployment serves — public, before any session.

    The frontend reads it before it renders an invitation, join-code or
    provisioning screen; the answer is built from the flags that mount the
    blocks (``services.surface_capabilities``).
    """

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    @extend_schema(
        tags=["Workspaces"],
        description=(
            "Which surfaces this deployment serves (invitations, join codes, "
            "access state, provisioning, internal API) and who may create a "
            "workspace. Public, unauthenticated; every key always present."
        ),
        responses={200: WorkspacesCapabilitiesResponseSerializer},
    )
    def get(self, request):  # noqa: R007
        return StapelResponse(
            WorkspacesCapabilitiesResponseSerializer(services.surface_capabilities())
        )
