"""Service-layer helpers for workspaces (creation, invites, provision, suspension)."""

import logging
import os
import uuid
from datetime import timedelta
from secrets import token_urlsafe

import requests
from django.conf import settings
from django.core.exceptions import FieldError, ValidationError
from django.db import models, transaction
from django.utils import timezone
from django.utils.text import slugify

from stapel_core.comm import call, emit
from stapel_core.comm.exceptions import (
    FunctionCallError,
    FunctionNotRegistered,
    FunctionRouteNotConfigured,
)
from stapel_core.django.peers import service_answered
from stapel_core.django.workspaces import invalidate_membership_cache
from stapel_core.signals import workspace_member_changed

from .conf import (
    CREATE_POLICY_CLOSED,
    CREATE_POLICY_OPEN,
    email_initial_password,
    login_grant_ttl_seconds,
    resend_cooldown_seconds,
    rotate_token_on_resend,
    workspace_create_policy,
    workspaces_settings,
)
from .dto import WorkspaceSecuritySettings
from .entitlements import (
    ENT_MEMBERS_MAX,
    EntitlementDenied,
    check_org_entitlement,
    debit_provision_credits,
    member_seats_quantity,
    refund_provision_credits,
)
from .capabilities import capabilities_for
from .events import (
    EVENT_WORKSPACE_DELETED,
    EVENT_WORKSPACE_INVITATION_REVOKED,
    EVENT_WORKSPACE_JOIN_REQUEST_APPROVED,
    EVENT_WORKSPACE_JOIN_REQUEST_CANCELLED,
    EVENT_WORKSPACE_JOIN_REQUEST_DECLINED,
    EVENT_WORKSPACE_JOIN_REQUEST_SUBMITTED,
    EVENT_WORKSPACE_MEMBER_PASSWORD_RESET,
    EVENT_WORKSPACE_MEMBER_PROVISIONED,
    EVENT_WORKSPACE_MEMBER_REMOVED,
    EVENT_WORKSPACE_MEMBER_ROLE_CHANGED,
    EVENT_WORKSPACE_MEMBER_SUSPENDED,
    EVENT_WORKSPACE_MEMBER_UNSUSPENDED,
    EVENT_WORKSPACE_PERSONAL_CREATED,
)
from .audit import record_audit  # noqa: F401 - the one write path; see audit.py
from .models import (
    SUSPENSION_ACCOUNT_DEACTIVATED,
    SUSPENSION_NO_MFA,
    AuditAction,
    InvitationStatus,
    JoinRequest,
    JoinRequestStatus,
    MFAEnforcementState,
    ProvisionState,
    Role,
    Workspace,
    WorkspaceInvitation,
    WorkspaceMember,
    WorkspaceMemberRemoval,
    WorkspaceMFAEnforcement,
    WorkspaceProvisionOperation,
    WorkspaceType,
)

logger = logging.getLogger(__name__)


def _make_unique_slug(name: str) -> str:
    """A free slug for ``name`` (``base``, ``base-2``, …) in a bounded number of queries.

    The numbered candidate starts from a COUNT of the namesakes rather than
    from 2: a probe of ``base-2``, ``base-3``… costs one query per workspace
    that already carries the name, and every personal workspace is called
    "Personal" — the thousandth signup paid a thousand queries, inside the
    window in which its client is already reading the workspace list.
    """
    base = slugify(name)[:48] or "workspace"
    taken = Workspace.objects.filter(slug__startswith=base)
    if not taken.filter(slug=base).exists():
        return base
    n = taken.filter(slug__startswith=f"{base}-").count() + 2
    for step in range(4):
        candidate = f"{base}-{n + step}"
        if not taken.filter(slug=candidate).exists():
            return candidate
    return f"{base}-{uuid.uuid4().hex[:15]}"


@transaction.atomic
def create_workspace(
    *,
    user,
    name: str,
    slug: str | None = None,
    type: str = WorkspaceType.WORK,
    workspace_id: uuid.UUID | str | None = None,
) -> Workspace:
    """Create a workspace and seed the owner membership.

    ``workspace_id`` pins the id instead of minting one: the instance's
    default workspace is named in settings (``DEFAULT_WORKSPACE_ID``) before
    it exists, and :func:`provision_space` creates it under that name.
    """
    if not slug:
        slug = _make_unique_slug(name)
    extra = {"id": uuid.UUID(str(workspace_id))} if workspace_id else {}
    ws = Workspace.objects.create(name=name, slug=slug, type=type, owner=user, **extra)
    WorkspaceMember.objects.create(
        workspace=ws, user=user, role=Role.OWNER, accepted_at=timezone.now()
    )
    # Transactional outbox: leaves iff this transaction commits.
    emit(
        "workspace.created",
        {
            "workspace_id": str(ws.id),
            "owner_id": str(user.pk),
            "name": ws.name,
            "type": ws.type,
        },
    )
    workspace_member_changed.send(
        sender=WorkspaceMember, workspace=ws, user=user, role=Role.OWNER, action="added"
    )
    return ws


def provision_space(*, owner, name: str, workspace_id: uuid.UUID | str) -> tuple[Workspace, bool]:
    """Ensure the workspace ``workspace_id`` exists, owned by ``owner``.

    The operator's way to found a space where the API may not (creation
    policy ``closed``, or ``instance_owner`` before the instance has an
    owner: that owner IS the owner of ``DEFAULT_WORKSPACE_ID``, so the first
    one cannot come through the API). Idempotent, so bootstrap can run it on
    every start: an existing workspace is returned as is, never renamed or
    re-owned. Returns ``(workspace, created)``.
    """
    with transaction.atomic():
        existing = Workspace.objects.filter(pk=uuid.UUID(str(workspace_id))).first()
        if existing is not None:
            return existing, False
        return create_workspace(user=owner, name=name, workspace_id=workspace_id), True


def ensure_personal_workspace(user) -> Workspace:
    """Auto-create a Personal workspace on first login if one doesn't exist.

    The whole body is one transaction, emits included. ``create_workspace``
    carries its own ``@transaction.atomic``, so without this outer block it
    COMMITTED before these two emits ran and they landed in autocommit —
    outbox rows detached from the rows they describe, which is the failure
    stapel-core's ``EMIT_OUTSIDE_ATOMIC`` guard names. Observed on a
    deployed stand 2026-09-12: every anonymous enrol logged two
    "called outside transaction.atomic()" warnings from here. The workspace
    itself was fine (committed by the inner block) — it is the events that
    were one crash away from never existing for a workspace that does.
    """
    with transaction.atomic():
        # Serialised per account on the account's own row: the
        # ``user.registered`` subscriber and the list read
        # (``ENSURE_LANDING_ON_LIST``) can both arrive for a fresh account
        # within the same second, and a bare check-then-create lets both
        # create. The second caller waits here and then finds the first
        # one's workspace.
        from django.contrib.auth import get_user_model

        get_user_model().objects.select_for_update().filter(pk=user.pk).first()
        existing = Workspace.objects.filter(
            owner=user, type=WorkspaceType.PERSONAL, deleted_at__isnull=True
        ).first()
        if existing:
            return existing
        ws = create_workspace(user=user, name="Personal", type=WorkspaceType.PERSONAL)
        # Identity fields ride along so a consumer can mirror the account
        # honestly (a guest as a guest); privileges never do.
        emit(
            EVENT_WORKSPACE_PERSONAL_CREATED,
            {
                "workspace_id": str(ws.id),
                "user_id": str(user.pk),
                "is_anonymous": bool(getattr(user, "is_anonymous", False)),
                "auth_type": getattr(user, "auth_type", None),
                "email": getattr(user, "email", None) or None,
            },
        )
        emit(
            "workspace.member_joined",
            {
                "workspace_id": str(ws.id),
                "user_id": str(user.pk),
                "role": str(Role.OWNER),
            },
        )
        return ws


def land_registered_account(payload: dict):
    """Apply the street landing policy to the account a ``user.registered`` names.

    The one body behind both transports: the in-process ``@on_action``
    subscriber (``actions.handle_user_registered``) and the broker consumer
    (``consume_auth_events``). Idempotent and serialised through
    :func:`ensure_personal_workspace`, so both running for one event yields
    one workspace and one ``workspace.personal.created``.

    A missing local row is materialised from the payload through core's
    ``ensure_shadow_user`` (a broker consumer normally beats the JWT seam to
    it); in authoritative-user-store mode that returns ``None`` and the event
    is skipped. Returns ``(user, workspace)``: ``user`` is ``None`` when the
    account is unknown here, ``workspace`` is ``None`` when the landing mode
    creates nothing.
    """
    user_id = (payload or {}).get("user_id")
    if not user_id:
        raise ValueError(f"user.registered event missing user_id: {payload!r}")
    from django.contrib.auth import get_user_model
    from stapel_core.django.users import ensure_shadow_user

    user = get_user_model().objects.filter(pk=user_id).first()
    if user is None:
        user = ensure_shadow_user(user_id, payload)
    if user is None:
        return None, None
    return user, resolve_landing_workspace(user, origin="street")


def resolve_landing_workspace(user, *, origin: str = "street") -> Workspace | None:
    """Canon landing-mandate policy for a freshly (re)appearing account.

    Org-program #85 (mandate-model vardict, 2026-08-03): before this, the
    ONLY caller-facing primitive was :func:`ensure_personal_workspace`,
    which is unconditional — every product subscriber to ``user.registered``
    that called it made "become OWNER of a personal workspace" the
    inescapable fate of every signup. That is a product policy wearing a
    library function's clothes: this canon is the seam that lets a host
    CHOOSE the policy instead of forking the subscriber.

    ``origin`` describes what the CALLER already knows about how the
    account got here:

    * ``"invited"`` — the account's membership was (or will be) created by
      a *separate* mechanism, :func:`accept_invitation`. This canon is a
      deliberate no-op for that origin: acting here too would either
      duplicate the invite's own membership or race it. Returns ``None``.
    * anything else (``"street"``, ``"anon"``, ...) — no invitation context;
      the account showed up on its own. Governed by the
      ``STREET_LANDING_MODE`` setting (default ``"personal"``):

      - ``"personal"``: :func:`ensure_personal_workspace` — the historical
        behavior, preserved byte-for-byte so an existing deployment that
        never touches the setting sees no change at all.
      - ``"none"``: no workspace is created; the account is a guest per
        :func:`~stapel_workspaces.permissions.is_guest` until somebody
        invites it. This is the closed-organization shape from the owner's
        mandate-model decision — a host opts in explicitly, it is never the
        default for an existing install.

    Any other value of ``STREET_LANDING_MODE`` is treated as ``"none"``
    (fail toward NOT minting an unrequested workspace, the safer side of an
    admin typo — the opposite failure, silently making everyone an owner
    again, is exactly what #85 exists to stop being the default).
    """
    if origin == "invited":
        return None
    mode = workspaces_settings.STREET_LANDING_MODE
    if mode == "personal":
        return ensure_personal_workspace(user)
    return None


class WorkspaceDeletionRefused(Exception):
    """A deletion this module refuses, carrying the code that says why.

    An exception rather than a returned sentinel because the refusals are
    preconditions of a transaction: raising unwinds it, and a caller cannot
    forget to check.
    """

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def deletion_block_reason(workspace) -> str:
    """Why *workspace* cannot be deleted, as an error code, or ``""``.

    ONE evaluation with TWO readers: the refusal inside
    :func:`delete_workspace`, and the ``delete_blocked_reason`` the detail
    response hands a client so its danger zone can render the reason instead
    of discovering it on click. Splitting them would let a button promise
    what the server refuses — the same defect ``can_create_workspace``
    exists to prevent one endpoint earlier.

    Ownership is NOT judged here: that is the caller's own authority, checked
    at the door, and it varies per request while these two facts are
    properties of the workspace itself.
    """
    from .errors import (
        ERR_409_WORKSPACE_IS_INSTANCE_DEFAULT,
        ERR_409_WORKSPACE_IS_PERSONAL,
    )

    configured = str(workspaces_settings.DEFAULT_WORKSPACE_ID or "").strip()
    if configured and str(workspace.id) == configured:
        return ERR_409_WORKSPACE_IS_INSTANCE_DEFAULT
    # Conditional on the landing mode on purpose: under "none" nothing
    # re-mints a personal workspace, so this refusal's stated reason would
    # simply be false and the deletion is a legitimate act.
    if (
        workspace.type == WorkspaceType.PERSONAL
        and str(workspaces_settings.STREET_LANDING_MODE or "").strip() == "personal"
    ):
        return ERR_409_WORKSPACE_IS_PERSONAL
    return ""


@transaction.atomic
def delete_workspace(
    *, workspace: Workspace, actor, reverify_actor: bool = False
) -> Workspace:
    """Move a workspace to its terminal state, and tell the fleet.

    A terminal ``deleted_at``, not a row removal. Peers key their data by
    this id and this module has no authority over their tables, so the row
    stays resolvable and the EVENT carries the news; the audit stream lives
    in the core event store and outlives the row by construction, which a
    hard delete would leave pointing at a workspace nobody can name.

    Raises :class:`WorkspaceDeletionRefused` for the cases
    :func:`deletion_block_reason` names, and ``Workspace.DoesNotExist`` when
    the row disappeared between the caller's read and the lock. With
    ``reverify_actor=True`` (the library's door) raises
    :class:`ActorMandateLost` when *actor* is no longer an owner under it.
    """
    reason = deletion_block_reason(workspace)
    if reason:
        raise WorkspaceDeletionRefused(reason)
    locked = lock_workspace(workspace)
    if locked is None:
        raise Workspace.DoesNotExist("workspace is gone")
    if reverify_actor:
        _reverify_actor(locked.pk, actor, owner=True)
    # Counted before the write: a subscriber sizing its own cleanup needs
    # this number and cannot ask for it afterwards.
    member_count = WorkspaceMember.objects.active().filter(workspace=locked).count()
    locked.deleted_at = timezone.now()
    locked.save(update_fields=["deleted_at"])
    emit(
        EVENT_WORKSPACE_DELETED,
        {
            "workspace_id": str(locked.id),
            "owner_id": str(locked.owner_id),
            "deleted_by": str(getattr(actor, "pk", actor)),
            "type": str(locked.type),
            "member_count": member_count,
        },
    )
    record_audit(workspace=locked, action=AuditAction.DELETED, actor=actor)
    return locked


# ---------------------------------------------------------------------------
# stapel-profiles integration — by NAME over comm, never by symbol
# ---------------------------------------------------------------------------
#
# This module's own convention (MODULE.md: "Stapel modules never import each
# other; all cross-module communication goes through stapel-core") rules out
# ``from stapel_profiles... import ...`` here — same as every other sibling
# seam in this file (auth, notifications, billing), all of which go through
# stapel-core instead of a direct import.
#
# Until 0.21.0 that convention was honoured in the letter and broken in the
# spirit: a helper asked Django's app registry whether ``stapel_profiles``
# ran in THIS process and then resolved that module's internals by dotted
# path (``validate_display_name``, ``get_profile_model``,
# ``publish_profile_changed``). It was the fleet's only cross-module symbol
# resolution, and it made a product feature a function of topology — where
# profiles is its own container (a client fleet's actual deployment) the roster's
# name-edit endpoint answered a PERMANENT ``error.503.profiles_unavailable``
# whose remediation told the caller to wait for a module that was never
# coming.
#
# The verdict (`tasks/who-owns-the-name-write.md`): authority decides, the
# owner writes. The endpoint stays here — rank semantics ("only an owner
# renames an owner") live nowhere else — and the write goes through named
# comm operations stapel-profiles publishes, exactly as ``billing.debit``
# lets this module move credits in billing's ledger. Comm Functions are
# topology-independent by construction: in-process in a monolith, internal
# HTTP/NATS in a split deployment, chosen by STAPEL_COMM, not by code here.
#
# Deployment floor: stapel-profiles >= 0.10 (the release that publishes
# these three). ``checks.check_profiles_name_write_wired`` says so out loud
# at startup when neither a provider nor a route can be found.
SET_DISPLAY_NAME = "profiles.set_display_name"
VALIDATE_DISPLAY_NAME = "profiles.validate_display_name"
DISPLAY_NAMES = "profiles.display_names"

#: Refusal reasons ``profiles.set_display_name`` answers with that are name
#: verdicts: the wire form is the trailing name of stapel-profiles' own
#: ``error.400.display_name_*`` keys, which this module re-declares, so the
#: mapping back is a prefix and not a translation table that can drift.
_DISPLAY_NAME_REASON_PREFIX = "display_name_"


# PROFILES_SERVICE_URL follows the same flat-setting canon as FRONTEND_URL
# above and stapel-core's WORKSPACES_SERVICE_URL: unset (the default) turns
# the HTTP read fallback off, no network attempt is ever made, and every
# caller falls back to WorkspaceMember.display_name_hint alone.
def _profiles_service_url() -> str:
    return (
        getattr(settings, "PROFILES_SERVICE_URL", "")
        or os.environ.get("PROFILES_SERVICE_URL", "")
    ).rstrip("/")


def check_display_name(value: str) -> str | None:
    """stapel-profiles' name canon, asked by name. Error key, or ``None``.

    The single canon for what a display name may contain — minimum length,
    control/invisible characters, emoji. This module deliberately owns NO
    second copy of those rules: profiles' llms.txt names re-deriving them as
    the mistake, and a weaker duplicate inside the framework that canonizes
    the original is exactly the drift the fleet keeps paying for.

    Returns one of the four ``error.400.display_name_*`` keys this module
    re-declares, or ``None`` when the name is fine.

    **Best-effort, and deliberately so.** When profiles publishes no
    reachable provider the answer is ``None`` — the same "no canon here"
    this module answered before 0.21.0 when the sibling was not in the
    process. Nothing is substituted for it: a made-up local rule is the
    drift above. The two callers cover the gap differently, and both are
    honest about it — a member rename cannot silently skip the canon
    because ``set_profile_display_name`` re-runs it INSIDE profiles and
    fails loudly if that call cannot be made at all, while an invitation's
    local name hint keeps exactly the rule this module already applied to
    the same column at invite time (the storage ceiling).

    The length CEILING is not part of this: 35 characters is a storage fact
    that ``Profile.display_name`` and ``WorkspaceInvitation.display_name_hint``
    both declare, enforced as the serializer field's ``max_length``
    (``error.400.field.max_length``).
    """
    try:
        result = call(VALIDATE_DISPLAY_NAME, {"display_name": value}) or {}
    except (FunctionNotRegistered, FunctionRouteNotConfigured) as exc:
        logger.debug(
            "%s has no provider in this deployment (%s) — the name canon is "
            "not applied here",
            VALIDATE_DISPLAY_NAME,
            exc,
        )
        return None
    except FunctionCallError:
        logger.warning("%s failed", VALIDATE_DISPLAY_NAME, exc_info=True)
        return None
    if result.get("ok"):
        return None
    return _error_key_for_reason(result.get("reason"))


def _error_key_for_reason(reason) -> str | None:
    """profiles' structural ``reason`` -> the error key to answer with.

    ``display_name_emoji`` -> ``error.400.display_name_emoji``: the same
    string key, the same English, the same remediation a frontend already
    branches on when stapel-profiles itself refused the write. Any other
    reason (today: ``no_display_name_field`` — this deployment's profile
    model carries no name at all, §66) is not something the caller can edit,
    so it collapses onto the 503 the absent-module case answers with.
    """
    if isinstance(reason, str) and reason.startswith(_DISPLAY_NAME_REASON_PREFIX):
        return f"error.400.{reason}"
    return None


def set_profile_display_name(user_id, display_name: str) -> str | None:
    """Write *display_name* as the canonical name of *user_id*.

    Returns ``None`` on success, or the error key the caller must answer
    with — so the endpoint's refusal vocabulary is decided here, in one
    place, from one structural result.

    The canonical name lives in stapel-profiles and nowhere else — writing
    ``WorkspaceMember.display_name_hint`` instead would be writing a field
    that goes dark the moment a profile exists (see its docstring in
    ``models.py``), i.e. a rename the person renamed never sees. So this is
    a call to ``profiles.set_display_name``, the named write that module
    publishes: it validates against its own canon, resolves the possibly
    host-swapped profile model, creates the row when the person has never
    opened the profile screen, and publishes ``profile.changed`` so every
    downstream consumer of that name follows. None of those four things is
    reimplemented here, and after 0.21.0 none of them CAN be — there is no
    seam left to reach them through.

    The three failure keys, and why they are three:

    * ``error.400.display_name_*`` — profiles refused the name. Verbatim
      passthrough of its own keys; the frontend that highlights the field on
      a refusal from ``PATCH /profiles/me`` behaves identically here.
    * ``error.503.profiles_not_configured`` — no provider and no route.
      A CONFIGURATION fact (env-address-class v2 §2): deterministic, fixed
      by editing this deployment's STAPEL_COMM, and it will NOT heal on its
      own. Telling the caller to wait would be the lie 0.19.0 told.
    * ``error.503.profiles_unavailable`` — the call was made and failed, or
      profiles answered a refusal that is not about the name. Genuinely
      transient / genuinely someone else's outage: ``wait_and_retry`` is
      true here and only here.
    """
    from .errors import ERR_503_PROFILES_NOT_CONFIGURED, ERR_503_PROFILES_UNAVAILABLE

    try:
        result = call(
            SET_DISPLAY_NAME,
            {"user_id": str(user_id), "display_name": display_name},
        ) or {}
    except (FunctionNotRegistered, FunctionRouteNotConfigured) as exc:
        # Loud, and at ERROR: this is a deployment that ships the roster's
        # name-edit endpoint with nothing behind it, and every request to it
        # will fail the same way until somebody edits configuration.
        logger.error(
            "%s is not wired in this deployment (%s) — the roster cannot "
            "write a canonical name here. Either co-mount stapel-profiles "
            ">= 0.10 in this process or add a STAPEL_COMM FUNCTION_ROUTES "
            "entry for 'profiles.' pointing at the service that runs it.",
            SET_DISPLAY_NAME,
            exc,
        )
        return ERR_503_PROFILES_NOT_CONFIGURED
    except FunctionCallError:
        logger.warning("%s failed", SET_DISPLAY_NAME, exc_info=True)
        return ERR_503_PROFILES_UNAVAILABLE

    if result.get("ok"):
        return None
    # A name verdict passes through keyed; anything else (a deployment whose
    # profile model has no display_name at all) is not the caller's to fix
    # and is not a transient outage either — but it IS "profiles cannot
    # serve this", which is what the pre-existing 503 key already says.
    return _error_key_for_reason(result.get("reason")) or ERR_503_PROFILES_UNAVAILABLE


def _fetch_profile_display_names(user_ids) -> dict:
    """Best-effort ``{str(user_id): display_name}`` from stapel-profiles.

    Only ids with a NON-EMPTY name there are present in the result — an id
    with no profile row, or an empty ``display_name``, is simply absent,
    never a placeholder (mirrors ``ProfileBatchResponse``'s own "missing is
    not invented" contract). Callers fall back further to
    ``WorkspaceMember.display_name_hint`` for anything absent here.

    Best-effort like every other optional cross-service seam this module
    already has (auth/notifications/billing): no provider, no route, a
    transport error, a routing miss (this service and stapel-profiles
    disagree about the path — see ``service_answered``), or any non-200 all
    degrade to ``{}`` rather than raising. A member's name is cosmetic; it
    is never worth failing a roster over.
    """
    ids = list(dict.fromkeys(str(uid) for uid in user_ids))
    if not ids:
        return {}

    # comm FIRST, and it covers both topologies: in a monolith the transport
    # is in-process, so the sibling sitting right there in INSTALLED_APPS is
    # found without any service URL (nobody points a service at itself —
    # measured live on a client stand 2026-08-05: profiles installed in the same
    # process, name never found, invitation emails addressed from a bare
    # email address); in a split deployment the same call goes over the
    # configured route. profiles.display_names is swap-aware on its side, so
    # a host that put its names on its own extended Profile is honoured
    # (SWAP001) without this module knowing that model exists.
    try:
        result = call(DISPLAY_NAMES, {"user_ids": ids}) or {}
        names = {
            str(uid): name
            for uid, name in (result.get("display_names") or {}).items()
            if (name or "").strip()
        }
        if names:
            return names
    except (FunctionNotRegistered, FunctionRouteNotConfigured) as exc:
        # Not an error: a deployment may serve names over the HTTP batch
        # below (stapel-profiles < 0.10, which published no functions), or
        # may have no profiles at all.
        logger.debug("%s unavailable (%s)", DISPLAY_NAMES, exc)
    except FunctionCallError:
        logger.warning("%s failed", DISPLAY_NAMES, exc_info=True)

    # HTTP fallback: stapel-profiles' public, AllowAny
    # ``POST /profiles/api/v1/batch`` — built by that module for exactly this
    # "resolve many ids at once" shape — using stapel-core's own peer-client
    # discipline (``service_answered``: a routing 404 is never a verdict)
    # rather than reading a network hiccup as "nobody has a name". Kept for
    # deployments wired that way before profiles published a read function.
    base = _profiles_service_url()
    if not base:
        return {}
    try:
        headers = {"Accept": "application/json"}
        api_key = os.environ.get("SERVICE_API_KEY", "")
        if api_key:
            headers["X-API-KEY"] = api_key
        resp = requests.post(
            f"{base}/profiles/api/v1/batch",
            json={"user_ids": ids},
            headers=headers,
            timeout=3.0,
        )
        if resp.status_code == 404 and not service_answered(resp):
            logger.warning(
                "stapel-profiles batch endpoint not found at %s (routing, "
                "not the view — path skew between this service and "
                "stapel-profiles)",
                base,
            )
            return {}
        if resp.status_code != 200:
            logger.warning(
                "stapel-profiles batch lookup failed: HTTP %s", resp.status_code
            )
            return {}
        payload = resp.json()
        return {
            p["user_id"]: p["display_name"]
            for p in payload.get("profiles", [])
            if p.get("display_name")
        }
    except Exception:
        logger.warning("stapel-profiles batch lookup errored", exc_info=True)
        return {}


class LastOwnerError(Exception):
    """The write would leave the workspace with no owner.

    Raised by :func:`change_member_role` / :func:`remove_member` when the
    invariant is re-checked under the workspace lock and no other owner is
    left. The view renders it as ``error.403.last_owner_cannot_be_removed``.
    """


def lock_workspace(workspace) -> Workspace | None:
    """Take the workspace's row lock — the mutex of every seat/owner write.

    Accepts a :class:`~stapel_workspaces.models.Workspace` or its id and
    returns the freshly locked row (``None`` when it is gone or
    soft-deleted). Callers must already be inside ``transaction.atomic``.

    Every path that changes WHO is in a workspace — invite, resend, accept,
    provision, role change, removal — takes this lock BEFORE reading the
    counts it decides on, and always in this order (workspace row first,
    then the invitation/member row), so the paths cannot deadlock against
    each other. Deciding on a count read outside the lock is deciding on a
    snapshot another transaction is already invalidating: two last-owner
    demotions each saw a second owner, two invite batches each saw the last
    free seat, and both committed.

    SQLite ignores ``SELECT ... FOR UPDATE`` (Django's backend has no
    support flag for it), so the serialization this buys is real only on a
    locking database. The decisions themselves are re-made inside the lock
    either way, which is what the tests pin.
    """
    workspace_id = getattr(workspace, "pk", workspace)
    return (
        Workspace.objects.select_for_update()
        .filter(pk=workspace_id, deleted_at__isnull=True)
        .first()
    )


def lock_workspaces(workspace_ids) -> list:
    """Lock several workspace rows, in ascending id order; returns the ids.

    For the writes that reach member rows across workspaces at once (an
    account's erasure, a user merge): they take every affected workspace's
    lock before the first member row, like :func:`lock_workspace` does for
    one, and in one fixed order, so two of them cannot deadlock against
    each other either. Soft-deleted workspaces are locked too: their member
    rows are written all the same. Callers must be inside
    ``transaction.atomic``.
    """
    ids = {wid for wid in workspace_ids if wid is not None}
    if not ids:
        return []
    return list(
        Workspace.objects.select_for_update()
        .filter(pk__in=ids)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


class ActorMandateLost(Exception):
    """The acting member no longer holds the mandate this write needs.

    Raised under :func:`lock_workspace` when the actor was removed,
    suspended or demoted after the door checked them and before the write
    got the lock. ``error_key``/``params`` are the 403 the door itself
    would answer now; views render them as is.
    """

    def __init__(self, error_key: str, params: dict | None = None):
        self.error_key = error_key
        self.params = params or {}
        super().__init__(error_key)


def _reverify_actor(
    workspace_id,
    actor,
    capability: str | None = None,
    *,
    owner: bool = False,
) -> WorkspaceMember | None:
    """Re-read *actor*'s mandate inside the caller's workspace lock.

    The door's capability check reads the membership before the service
    takes :func:`lock_workspace`; a removal, demotion or suspension of the
    actor committed in between would otherwise still let the write through.
    Every role or membership write takes the workspace lock first (an
    account erasure and a user merge through :func:`lock_workspaces`), so
    the row read here, after it, is the mandate at the moment of the write.
    The
    read takes no row lock on purpose: the caller already holds the
    workspace and the target row, and locking a second member row would
    deadlock against bulk member updates that take rows in their own order.
    A writer that changes only the actor's row without the workspace lock
    (a suspension) and commits after this read is ordered after the write.

    Checks, in the door's order: an admitted membership (accepted, not
    suspended, in a live workspace), the MFA policy, *capability*, and the
    owner-only gate when *owner*. The rank ceiling is :func:`_reverify_rank`.
    ``actor=None`` is a system write with no mandate to check. Raises
    :class:`ActorMandateLost`; returns the row.

    A pure read: a member whose second factor a ``require_mfa`` workspace
    has not seen confirmed is refused here, never asked about. Asking
    suspends on a "no" and sends the letter, which a rollback of this
    transaction cannot take back; the door asks on the next request.
    """
    from .capabilities import role_has_capability
    from .errors import (
        ERR_403_FORBIDDEN_WORKSPACE,
        ERR_403_MEMBERSHIP_SUSPENDED,
        ERR_403_MISSING_CAPABILITY,
    )
    from .permissions import role_at_least

    if actor is None:
        return None
    actor_id = getattr(actor, "pk", actor)
    membership = (
        WorkspaceMember.objects.filter(
            workspace_id=getattr(workspace_id, "pk", workspace_id),
            user_id=actor_id,
            workspace__deleted_at__isnull=True,
        )
        .accepted()
        .first()
    )
    if membership is None:
        raise ActorMandateLost(ERR_403_FORBIDDEN_WORKSPACE)
    if membership.suspended_at is not None:
        raise ActorMandateLost(
            ERR_403_MEMBERSHIP_SUSPENDED,
            {"reason": membership.suspension_reason},
        )
    if membership.mfa_compliant is not True and security_settings_for(
        membership.workspace
    ).require_mfa:
        raise ActorMandateLost(ERR_403_FORBIDDEN_WORKSPACE)
    if capability and not role_has_capability(membership.role, capability):
        raise ActorMandateLost(ERR_403_MISSING_CAPABILITY, {"capability": capability})
    if owner and not role_at_least(membership.role, Role.OWNER):
        raise ActorMandateLost(ERR_403_FORBIDDEN_WORKSPACE)
    return membership


def _reverify_rank(membership: WorkspaceMember | None, *roles) -> None:
    """The rank ceiling of a re-read mandate: no role in *roles* outranks it.

    *roles* are the roles handed out and the roles of the members acted on.
    No-op for a system write (``membership is None``).
    """
    from .capabilities import role_exceeds_rank
    from .errors import ERR_403_ROLE_EXCEEDS_INVITER_RANK

    if membership is None:
        return
    for role in roles:
        if role and role_exceeds_rank(role, membership.role):
            raise ActorMandateLost(ERR_403_ROLE_EXCEEDS_INVITER_RANK, {"role": str(role)})


class PhoneInvitationsDisabled(Exception):
    """A phone invitation was asked for while ``WORKSPACES_PHONE_INVITATIONS``
    is off: nothing is created, nothing is texted."""

    error_key = "error.400.phone_invitations_disabled"


def _refuse_phone_anchor() -> None:
    from .conf import phone_invitations_on

    if not phone_invitations_on():
        raise PhoneInvitationsDisabled()


@transaction.atomic
def invite_members(
    *,
    workspace: Workspace,
    emails=(),
    role: str,
    invited_by,
    display_name: str | None = None,
    phones=(),
    payload: dict | None = None,
    reverify_actor: bool = False,
) -> list[WorkspaceInvitation]:
    """Reserve seats and create the batch's invitations in one transaction.

    The seat ceiling is counted under :func:`lock_workspace` and the rows
    are written before the lock is released, so a seat cannot be sold
    twice: a second batch arriving at the same moment waits, then counts
    the rows this one has already committed. The view's own check is a
    hint that produces a readable 402 early; this one is the reservation.

    Raises :class:`~stapel_workspaces.entitlements.EntitlementDenied` when
    the plan cannot carry the batch, and ``Workspace.DoesNotExist`` when
    the workspace disappeared between the view's read and the lock. With
    ``reverify_actor=True`` (the library's door) raises
    :class:`ActorMandateLost` when *invited_by* no longer holds
    ``members.invite`` (or the rank for *role*) once the lock is taken; a
    host door acting on its own domain authority leaves it off and checks
    that authority itself under :func:`lock_workspace`.
    """
    emails = list(emails or ())
    phones = list(phones or ())
    if phones:
        _refuse_phone_anchor()
    locked = lock_workspace(workspace)
    if locked is None:
        raise Workspace.DoesNotExist("workspace is gone")
    if reverify_actor:
        _reverify_rank(
            _reverify_actor(locked.pk, invited_by, "members.invite"), role
        )
    verdict = check_org_entitlement(
        locked,
        ENT_MEMBERS_MAX,
        quantity=member_seats_quantity(locked, additional=len(emails) + len(phones)),
    )
    if not verdict.allowed:
        raise EntitlementDenied(ENT_MEMBERS_MAX, verdict)
    return [
        create_invitation(
            workspace=locked,
            email=email,
            role=role,
            invited_by=invited_by,
            display_name=display_name,
            payload=payload,
        )
        for email in emails
    ] + [
        create_invitation(
            workspace=locked,
            phone=phone,
            role=role,
            invited_by=invited_by,
            display_name=display_name,
            payload=payload,
        )
        for phone in phones
    ]


@transaction.atomic
def create_invitation(
    *,
    workspace: Workspace,
    email: str | None = None,
    role: str,
    invited_by,
    display_name: str | None = None,
    phone: str | None = None,
    payload: dict | None = None,
) -> WorkspaceInvitation:
    """Create — or refresh — the workspace's live invitation for *email*.

    One live invitation per address per workspace, and the database says
    so (``workspaces_invitation_one_live_per_email``). Inviting an address
    that already has an unresolved invitation used to insert a second row,
    and each row reserved its own seat: an admin re-sending from the
    invite modal instead of the resend button billed the org twice for one
    person and handed out two working tokens for one seat. The re-invite
    now lands on the existing row — role, name hint and TTL refreshed, the
    letter sent again — so the address has exactly one way in.

    The anchor is exactly one of *email* / *phone* (0.41). A phone is
    normalised to E.164 and the letter goes out as an SMS through the
    notifications seam (:data:`NOTIFICATION_INVITATION_PHONE`). *payload* is
    the host's opaque data for ``INVITATION_ACCEPT_HOOK``; a re-invite
    replaces it with the one sent now.
    """
    from .hooks import check_payload
    from .phones import normalize_phone

    if bool(email) == bool(phone):
        raise ValueError("an invitation needs exactly one of email / phone")
    if phone:
        _refuse_phone_anchor()
        normalized = normalize_phone(phone)
        if normalized is None:
            raise ValueError("not a valid international phone number")
        anchor = {"phone": normalized}
        email = ""
    else:
        email = email.lower().strip()
        anchor = {"email": email}
        phone = ""
    payload = check_payload(payload)
    expires_at = timezone.now() + timedelta(
        days=workspaces_settings.INVITATION_TTL_DAYS
    )
    invitation = (
        WorkspaceInvitation.objects.select_for_update()
        .unresolved()
        .filter(workspace=workspace, **anchor)
        .first()
    )
    if invitation is not None:
        invitation.role = role
        invitation.expires_at = expires_at
        invitation.display_name_hint = (display_name or "").strip()
        invitation.payload = payload
        invitation.save(
            update_fields=["role", "expires_at", "display_name_hint", "payload"]
        )
    else:
        invitation = WorkspaceInvitation.objects.create(
            workspace=workspace,
            email=email,
            phone=anchor.get("phone", ""),
            payload=payload,
            role=role,
            invited_by=invited_by,
            token=token_urlsafe(32),
            expires_at=expires_at,
            # A NAME HINT (this invite's "Name" field), not the canonical
            # name — see WorkspaceMember.display_name_hint's docstring for
            # why this module stores it at all despite the name living in
            # stapel-profiles.
            display_name_hint=(display_name or "").strip(),
        )
    record_audit(
        workspace=workspace,
        action=AuditAction.INVITATION_CREATED,
        actor=invited_by,
        subject_email=invitation.email,
        role=role,
        **_phone_audit(invitation),
    )
    _send_invitation_notification(invitation)
    return invitation


def _phone_audit(invitation: WorkspaceInvitation) -> dict:
    """Audit metadata naming a phone anchor — masked: the journal is readable
    by every member of the workspace, the full number only by its admins."""
    if not invitation.phone:
        return {}
    from .phones import mask_phone

    return {"subject_phone": mask_phone(invitation.phone)}


def _frontend_url(path: str) -> str:
    """Absolute frontend URL for *path* (FRONTEND_URL flat-setting canon)."""
    frontend_url = (getattr(settings, "FRONTEND_URL", "") or "").rstrip("/")
    return f"{frontend_url}{path}" if frontend_url else path


#: Notification type of the FIRST invitation letter to an address that
#: already has an account here.
NOTIFICATION_INVITATION = "workspace.invitation"
#: Notification type of the first invitation letter to an address with NO
#: account yet: the same link both creates the account and joins the
#: workspace, and that letter has to say so. Its own type in the
#: notifications catalog (>= 0.6.1) with its own template and copy.
NOTIFICATION_INVITATION_NEW_USER = "workspace.invitation.new_user"
#: Notification type of a re-delivery (admin "resend").
NOTIFICATION_INVITATION_REMINDER = "workspace.invitation.reminder"
#: Notification type of the receipt sent to the address that refused an
#: invitation. Carries no link: the invitation is closed, and declining
#: created no account to act with (>= stapel-notifications 0.12.0).
NOTIFICATION_INVITATION_DECLINE_CONFIRMED = "workspace.invitation.decline_confirmed"
#: Notification type of the answer sent to the inviter: their invitation was
#: refused (>= stapel-notifications 0.12.0).
NOTIFICATION_INVITATION_DECLINED = "workspace.invitation.declined"
#: Notification type of an invitation anchored on a PHONE (0.41): the SMS
#: carrying the link, for the first letter and for every resend alike (an
#: SMS has no room for a second copy, and a reminder costs the same).
NOTIFICATION_INVITATION_PHONE = "workspace.invitation.phone"


def _send_invitation_notification(
    invitation: WorkspaceInvitation,
    *,
    notification_type: str | None = None,
) -> None:
    """Ask stapel-notifications to deliver the invite email.

    Best-effort: a delivery hiccup must never break invitation creation —
    the invite stays listable/resendable either way.

    ``notification_type`` distinguishes the first letter from a
    re-delivery: the resend path passes
    :data:`NOTIFICATION_INVITATION_REMINDER` (its own type in the
    notifications catalog, >= 0.6.1), because "you are being reminded" is a
    different message from "you are being invited". Same variables either
    way.

    Left unset (the create path), the type is CHOSEN here, between
    :data:`NOTIFICATION_INVITATION` and
    :data:`NOTIFICATION_INVITATION_NEW_USER`, on whether the invited address
    already has an account. That branch is the whole reason the second type
    exists: its letter says "the button below creates your account and
    joins you", which is a lie to somebody who already has one and the only
    honest sentence for somebody who does not. The type, its template, its
    translation keys and its routing entry all shipped in stapel-
    notifications 0.6.1 — and for two minor versions nothing ever selected
    it, so every invitee got the has-an-account copy. ``tests/
    test_invitation_letter.py`` now fails if any ``workspace.*`` type in the
    catalog is unreachable from this module again.

    The branch deliberately changes NOTHING an outsider can observe. It is
    the same ``invitee`` row already fetched for ``user_id`` below, and:
    the create endpoint has no duplicate/exists branch, its 201 body is the
    same DTO either way, no event is emitted, and neither branch logs. The
    only difference is which of two letters lands in the invited address's
    OWN mailbox — the holder of that address learning a fact about their
    own address. Account existence stays answerable from outside only where
    this module deliberately answers it: ``email_registered`` on the
    token-gated, email-masked, throttled invitation preview.
    """
    if invitation.phone:
        from .conf import phone_invitations_on

        if phone_invitations_on():
            _send_phone_invitation_notification(invitation)
        else:
            logger.warning(
                "workspaces: SMS for invitation %s not sent: "
                "WORKSPACES_PHONE_INVITATIONS is off", invitation.pk,
            )
        return
    try:
        from django.contrib.auth import get_user_model
        from stapel_core.notifications import request_notification

        User = get_user_model()

        # Canonical frontend invite route (org-program spec §B1): the pair's
        # InviteAcceptFlow lives at /invite/{token}. FRONTEND_URL is the
        # established flat-setting canon for the frontend base URL here.
        accept_url = _frontend_url(f"/invite/{invitation.token}")

        inviter = invitation.invited_by
        inviter_name = ""
        if inviter is not None:
            # Canonical name lives in stapel-profiles (same best-effort HTTP
            # batch seam as the member roster's display_name, above) —
            # ``get_full_name()`` is usually empty and ``username`` is a
            # generated login that must never reach a human in an email.
            # Found 2026-08 (owner report): an inviter with no profile name
            # and no first/last name on the User row mailed the invitee a
            # string like "u_8f2a1c" as their name. Drop straight to the
            # email address instead — an address at least identifies who
            # sent it, where a generated login identifies nothing.
            profile_names = _fetch_profile_display_names([inviter.pk])
            inviter_name = (
                profile_names.get(str(inviter.pk))
                or (inviter.get_full_name() or "").strip()
                or inviter.email
                or ""
            )

        invitee = User.objects.filter(email__iexact=invitation.email).first()
        # Always carry the invitation's own address — it is the one thing
        # this function is certain of, and notifications treats an explicit
        # ``email`` as an override over its own contact-table lookup
        # (``recipient_email = email or (contact.email if contact else
        # None)`` in stapel-notifications services.process_notification).
        # ``user_id`` rides ALONGSIDE it (not instead of it) when the
        # invitee already has an account, purely so notifications can apply
        # that account's language/push/preference settings.
        #
        # Before this, a known invitee was targeted by user_id ALONE. That
        # works only when stapel-notifications' own UserContact table
        # happens to have a row for them — it does not look at the
        # account's own email field at all. An invitee who registered
        # before UserContact existed (or via a path that never wrote one)
        # has no row there, so the invite silently produced zero deliverable
        # channels: created (201), logged
        # "no email address for this recipient", nobody notified. Found on
        # a client sandbox 2026-08 by inviting a pre-existing account.
        target = {"email": invitation.email}
        if invitee is not None:
            target["user_id"] = str(invitee.pk)
        # The branch the second template was built for, off the row that was
        # fetched one line up anyway (see this function's docstring for why
        # it is not an account-existence oracle).
        if notification_type is None:
            notification_type = (
                NOTIFICATION_INVITATION
                if invitee is not None
                else NOTIFICATION_INVITATION_NEW_USER
            )
        handed_off = request_notification(
            notification_type,
            variables={
                "workspace_name": invitation.workspace.name,
                "inviter_name": inviter_name,
                "accept_url": accept_url,
            },
            source_service="workspaces",
            **target,
        )
        # The letter is with the mailer: start the cooldown clock. Written
        # here, on the ONE path that requests an invitation letter, so
        # "when was this address last mailed about this invitation" cannot
        # drift from "when did we last mail it" the way a caller-side stamp
        # would. A request that never got this far (no notifications module,
        # a transport error — the except below, or the seam answering False)
        # leaves the clock alone: no letter was sent, so nothing is owed a
        # cooldown and `last_sent_at` does not claim one.
        _stamp_sent(invitation, handed_off)
    except Exception:
        logger.exception(
            "failed to request invitation notification for %s", invitation.pk
        )


def _stamp_sent(invitation: WorkspaceInvitation, handed_off) -> None:
    """Stamp ``last_sent_at`` unless the notifications seam refused the request.

    ``request_notification`` answers False when the request never reached
    the bus; then nothing was sent and the invitation must not say it was.
    Any other answer is a hand-off (the seam's contract is True/False).
    """
    if handed_off is False:
        logger.warning(
            "invitation %s: the notification request was not queued; "
            "last_sent_at left unset",
            invitation.pk,
        )
        return
    stamped = timezone.now()
    WorkspaceInvitation.objects.filter(pk=invitation.pk).update(
        last_sent_at=stamped
    )
    invitation.last_sent_at = stamped


def _inviter_name(invitation: WorkspaceInvitation) -> str:
    inviter = invitation.invited_by
    if inviter is None:
        return ""
    names = _fetch_profile_display_names([inviter.pk])
    return (
        names.get(str(inviter.pk))
        or (inviter.get_full_name() or "").strip()
        or inviter.email
        or ""
    )


def _send_phone_invitation_notification(invitation: WorkspaceInvitation) -> None:
    """The SMS twin of :func:`_send_invitation_notification` (0.41).

    Same seam (``request_notification`` → stapel-notifications, which owns
    the SMS provider), same best-effort contract, same cooldown clock. The
    number travels as the explicit ``phone`` target; a ``user_id`` rides
    along only when an account has VERIFIED that number, so its language and
    preferences apply. One type for the first SMS and every resend.
    """
    try:
        from django.contrib.auth import get_user_model
        from stapel_core.notifications import request_notification

        target = {"phone": invitation.phone}
        try:
            invitee = (
                get_user_model()
                .objects.filter(phone=invitation.phone, is_phone_verified=True)
                .first()
            )
        except FieldError:
            # A user model without a verified phone: the number alone is
            # the address, which is all the built-in type needs.
            invitee = None
        if invitee is not None:
            target["user_id"] = str(invitee.pk)
        handed_off = request_notification(
            NOTIFICATION_INVITATION_PHONE,
            variables={
                "workspace_name": invitation.workspace.name,
                "inviter_name": _inviter_name(invitation),
                "accept_url": _frontend_url(f"/invite/{invitation.token}"),
            },
            source_service="workspaces",
            **target,
        )
        _stamp_sent(invitation, handed_off)
    except Exception:
        logger.exception(
            "failed to request phone invitation notification for %s", invitation.pk
        )


class _NoReceipt(Exception):
    pass


def _send_decline_notifications(
    invitation: WorkspaceInvitation, *, language: str | None = None
) -> None:
    """Tell both sides that an invitation was refused.

    Best-effort, and best-effort TWICE: each letter is requested inside its
    own guard, so a failing receipt cannot cost the inviter their answer,
    and neither can cost the invitee their 204. The refusal is complete the
    moment the row is written; nothing about the mail may reach back into
    it.

    **The receipt** goes to the invited ADDRESS, never to a session: the
    invitee usually has no account, which is the whole reason declining
    rests on the token (see :func:`decline_invitation`). A ``user_id``
    rides alongside the address only when an account happens to hold it, so
    notifications can apply that account's preferences — the same targeting
    the invitation letter uses, for the same reason.

    **The inviter's answer** carries the invited address and nothing else
    about whoever declined. That address is the one the inviter typed
    themselves; whether the person behind it has an account here, when they
    read the letter, or where from, is not theirs to learn from a refusal.

    **Language is stated, not pinned.** notifications owns the chain —
    recipient's choice, then the caller's statement, then the language last
    observed for them, then the SENDER's, and only then the project default
    (``stapel_notifications.language``). This function's whole job is to
    hand it the one fact it cannot derive: for the receipt, the language of
    the request that declined IS the invitee's own, so it is passed as
    *language*. For the inviter nothing is passed — they are a different
    reader, the decliner's language says nothing about them, and the chain
    already knows better: their stated preference, then their observed one,
    then whoever acted, then the project default.

    Overriding the active language around these calls would be worse than
    useless: it cannot beat the recipient's own preference (which is asked
    first) and it can only shadow the sender step, which is the step that
    keeps a Russian-market deployment writing Russian.
    """
    try:
        from django.contrib.auth import get_user_model
        from django.utils import translation

        from stapel_core.notifications import request_notification
    except Exception:
        logger.exception(
            "no notifications seam for the decline of %s", invitation.pk
        )
        return

    # A phone invitation gets no receipt: there is no mailbox to put it in,
    # and an SMS that only confirms a "no" is a cost nobody asked for.
    try:
        if not invitation.email:
            raise _NoReceipt
        target = {"email": invitation.email}
        invitee = (
            get_user_model().objects.filter(email__iexact=invitation.email).first()
        )
        if invitee is not None:
            target["user_id"] = str(invitee.pk)
        request_notification(
            NOTIFICATION_INVITATION_DECLINE_CONFIRMED,
            variables={"workspace_name": invitation.workspace.name},
            source_service="workspaces",
            language=language or translation.get_language(),
            **target,
        )
    except _NoReceipt:
        pass
    except Exception:
        logger.exception("failed to request decline receipt for %s", invitation.pk)

    try:
        inviter = invitation.invited_by
        if inviter is None or not (getattr(inviter, "email", "") or ""):
            return
        request_notification(
            NOTIFICATION_INVITATION_DECLINED,
            variables={
                "workspace_name": invitation.workspace.name,
                # The address the inviter typed, whichever anchor it is.
                "invitee_email": invitation.address,
            },
            source_service="workspaces",
            email=inviter.email,
            user_id=str(inviter.pk),
        )
    except Exception:
        logger.exception("failed to request decline notice for %s", invitation.pk)


#: comm Function owned by stapel-auth (>= 0.11): mints a single-use login
#: grant token bound to an email (org-program spec §B3).
ISSUE_LOGIN_GRANT = "auth.issue_login_grant"


class LoginGrantAlreadyIssued(Exception):
    """A live login grant already exists for this invitation (WORK-03).

    Carries ``retry_after`` seconds — the remainder of the grant's TTL,
    after which a genuine "the email never arrived" retry is allowed again.
    """

    def __init__(self, retry_after: int):
        self.retry_after = retry_after
        super().__init__(f"a login grant is live for {retry_after}s")


def _claim_login_grant_window(invitation: WorkspaceInvitation) -> int:
    """Atomically take the invitation's single live-grant slot.

    A conditional UPDATE, not a read-then-write: the row is claimed by the
    statement that finds it unclaimed (or expired), so two simultaneous
    claims of one invite token mint one grant and the loser is told when to
    come back. Returns 0 when the slot was taken here, else the seconds
    remaining.
    """
    ttl = login_grant_ttl_seconds()
    if ttl <= 0:
        return 0
    now = timezone.now()
    cutoff = now - timedelta(seconds=ttl)
    claimed = (
        WorkspaceInvitation.objects.filter(pk=invitation.pk)
        .filter(
            models.Q(login_grant_issued_at__isnull=True)
            | models.Q(login_grant_issued_at__lt=cutoff)
        )
        .update(
            login_grant_issued_at=now,
            login_grant_count=models.F("login_grant_count") + 1,
        )
    )
    if claimed:
        return 0
    issued_at = (
        WorkspaceInvitation.objects.filter(pk=invitation.pk)
        .values_list("login_grant_issued_at", flat=True)
        .first()
    )
    if issued_at is None:
        return 0
    remaining = ttl - (now - issued_at).total_seconds()
    return max(1, int(remaining + 0.999)) if remaining > 0 else 0


@transaction.atomic
def issue_invitation_login_grant(
    *, invitation: WorkspaceInvitation, language: str | None = None
) -> str:
    """Mint a login grant for a not-yet-registered invitee (claim step).

    Calls ``auth.issue_login_grant`` with ``create_if_missing`` — the
    verified account materializes when the holder exchanges the grant at
    auth's ``/grant/exchange/``. The invitation is deliberately NOT
    consumed: accept stays a separate, conscious step after account setup.

    ONE LIVE GRANT AT A TIME (WORK-03). The grant is single-use in auth,
    but nothing here stopped the same invite token from minting another
    one, and another: a link that leaked out of a mailbox was an unbounded
    supply of session-bearing credentials for that address. The slot is
    claimed by a conditional UPDATE inside this transaction — so two
    simultaneous claims produce one grant, and an auth failure rolls the
    claim back rather than burning the window — and it reopens after
    ``STAPEL_WORKSPACES["INVITATION_LOGIN_GRANT_TTL_SECONDS"]``, which is
    what makes "the email never arrived" still workable. Raises
    :class:`LoginGrantAlreadyIssued` while a grant is live.

    What cannot be fixed from this side: auth's ``ISSUE_LOGIN_GRANT_SCHEMA``
    takes only the email (``additionalProperties: false``), so the grant
    cannot be bound to this workspace, this invitation or a purpose, and
    its TTL is auth's own. Binding it needs a stapel-auth change; the
    window above is the containment this repository can give.

    comm wiring errors (``FunctionNotRegistered`` /
    ``FunctionRouteNotConfigured``) propagate to the caller — an invite
    flow without auth is meaningless, so the view degrades to 503, never
    to allow. The returned token is a credential: never log it.

    KNOWN GAP (a client audit, 2026-08-04), not fixable from this side:
    ``invitation.display_name_hint`` is deliberately NOT forwarded in the
    payload below. auth's ``ISSUE_LOGIN_GRANT_SCHEMA`` (functions.py) has no
    ``display_name`` property, ``LoginGrantService.issue``/the cache payload
    never stores one, and ``LoginGrantService.exchange`` calls
    ``_notify_user_registered(user, language=...)`` WITHOUT a
    ``display_name`` — so even if this call carried the hint, it would be
    silently dropped three times over before ``user.registered`` fires.
    Contrast ``auth.provision_user``, which already threads a
    ``display_name`` through to that same
    ``_notify_user_registered(display_name=...)`` call — this is the exact
    same plumbing, just missing on the grant path. Fixing it is a
    stapel-auth change (add the schema property, store it on the grant,
    pass it through on exchange), out of this module's repo. Until then, an
    invite accepted via the claim flow (a brand-new account) keeps its name
    ONLY as ``WorkspaceMember.display_name_hint`` — never in stapel-profiles
    — whereas an invite accepted by an ALREADY-registered account gets the
    hint on the membership row exactly the same way either way (see
    ``accept_invitation``).
    """
    remaining = _claim_login_grant_window(invitation)
    if remaining:
        raise LoginGrantAlreadyIssued(remaining)
    payload: dict = {
        "email": invitation.email,
        "verified_email": True,
        "create_if_missing": True,
    }
    if language:
        payload["language"] = language
    result = call(ISSUE_LOGIN_GRANT, payload) or {}
    # "A NEW PERSON APPEARED IN THE WORLD", recorded separately from "a known
    # person joined us" (INVITATION_ACCEPTED, which an existing account also
    # performs). The owner asked for both, and they genuinely differ: the claim
    # path is the only one where the account itself did not exist before.
    # `created` is auth's own answer — it knows whether it minted one; absent
    # (an older auth), no line rather than a guessed one.
    if result.get("created"):
        record_audit(
            workspace=invitation.workspace_id,
            action=AuditAction.ACCOUNT_CREATED_BY_INVITATION,
            subject_email=invitation.email,
            role=invitation.role,
        )
    return result["grant_token"]


@transaction.atomic
def revoke_invitation(
    *, invitation: WorkspaceInvitation, revoked_by, reverify_actor: bool = False
) -> WorkspaceInvitation:
    """Withdraw a live invitation on the workspace's behalf (#109).

    The admin-side terminal transition, the mirror of
    :func:`decline_invitation`: revoke is the *workspace* saying no,
    decline is the *invitee*. Both stay distinguishable in
    ``WorkspaceInvitation.status`` forever, and the freed seat is returned
    to the org immediately — ``pending()`` drives
    :func:`~stapel_workspaces.entitlements.member_seats_quantity`, so a
    revoked row stops being billed the moment this commits.

    Same compare-and-set as accept and decline, and for the same reason
    (0.10.0): the view's state check and this lock are two different reads,
    and the interval between them is exactly where the losing transition
    used to slip through. Re-reading under ``select_for_update().
    unresolved()`` means an accept that committed in that window makes
    ``locked`` None and this raises — the invitee is a member and the
    revocation honestly fails, instead of both "succeeding" and leaving a
    revoked-and-accepted row.

    Raises ``ValueError`` when the invitation is no longer actionable; the
    view maps it to the state error the caller can read.

    With ``reverify_actor=True`` (the library's door) the workspace row is
    locked first (the order every membership write takes) and
    :class:`ActorMandateLost` is raised when *revoked_by* lost
    ``members.invite`` before the lock — including when the workspace was
    soft-deleted meanwhile (nobody holds a mandate in a deleted workspace).
    """
    if reverify_actor:
        lock_workspace(invitation.workspace_id)
        _reverify_actor(invitation.workspace_id, revoked_by, "members.invite")
    locked = (
        WorkspaceInvitation.objects.select_for_update()
        .unresolved()
        .filter(pk=invitation.pk)
        .first()
    )
    if locked is None:
        raise ValueError("invitation is not pending")
    locked.revoked_at = timezone.now()
    # WHO, not only when. Same provenance shape as `invited_by` on the
    # opposite transition; see WorkspaceInvitation.revoked_by. The emit
    # below carried the actor from the start, but a bus message is not a
    # record this service can be asked a question about afterwards, so
    # "who withdrew that invite" had no answer at all in the API.
    locked.revoked_by = revoked_by
    locked.save(update_fields=["revoked_at", "revoked_by"])
    record_audit(
        workspace=locked.workspace_id,
        action=AuditAction.INVITATION_REVOKED,
        actor=revoked_by,
        subject_email=locked.email,
        role=locked.role,
        **_phone_audit(locked),
    )
    emit(
        EVENT_WORKSPACE_INVITATION_REVOKED,
        {
            "workspace_id": str(locked.workspace_id),
            "invitation_id": str(locked.pk),
            "role": str(locked.role),
            "revoked_by": str(revoked_by.pk),
        },
    )
    return locked


class InvitationResendCooldown(Exception):
    """A resend was refused because the address was mailed too recently.

    Carries ``retry_after`` — whole seconds until the next letter is
    allowed, always at least 1 — so the caller can answer with a number the
    admin can act on instead of a bare "no".
    """

    def __init__(self, retry_after: int):
        self.retry_after = retry_after
        super().__init__(f"resend cooldown: {retry_after}s remaining")


def resend_cooldown_remaining(invitation: WorkspaceInvitation) -> int:
    """Seconds before this invitation's address may be mailed again (0 = now).

    The clock is the most recent ``last_sent_at`` of ANY invitation to the
    same address in the same workspace, not just this row's. Both readings
    stop the same loop, but the address-wide one is the honest unit: the
    thing a resend loop damages is one person's inbox, and re-inviting the
    same address produces another row that would otherwise start with a
    fresh, empty clock.

    Returns 0 when the cooldown is disabled
    (``INVITATION_RESEND_COOLDOWN_SECONDS`` of 0 or None), when nothing was
    ever sent (rows predating the column; a deployment with no notifications
    service, where no letter exists to be repeated), or when the window has
    passed.
    """
    cooldown = resend_cooldown_seconds()
    if cooldown <= 0:
        return 0
    last_sent = (
        WorkspaceInvitation.objects.filter(
            workspace_id=invitation.workspace_id,
            last_sent_at__isnull=False,
            **(
                {"phone": invitation.phone}
                if invitation.phone
                else {"email__iexact": invitation.email}
            ),
        )
        .order_by("-last_sent_at")
        .values_list("last_sent_at", flat=True)
        .first()
    )
    if last_sent is None:
        return 0
    elapsed = (timezone.now() - last_sent).total_seconds()
    remaining = cooldown - elapsed
    return max(1, int(remaining + 0.999)) if remaining > 0 else 0


def resend_invitation(
    *, invitation: WorkspaceInvitation, actor=None
) -> WorkspaceInvitation:
    """Re-deliver an invitation: extend the TTL, mail it again (#109).

    The reason an admin resends is almost always that the first letter
    never arrived or the TTL ran out, so this deliberately accepts an
    EXPIRED invitation: the compare-and-set is the clock-free
    ``unresolved()``, which excludes exactly the three terminal timestamps
    and nothing else. An accepted, declined or revoked invitation is never
    resendable — those are decisions, not delivery failures.

    **Cooldown.** Raises :class:`InvitationResendCooldown` when the invited
    address was mailed less than
    ``STAPEL_WORKSPACES["INVITATION_RESEND_COOLDOWN_SECONDS"]`` ago (10
    minutes by default; see that key for why it is a per-address duration
    and not a per-caller DRF rate). The check is inside the row lock —
    two admins pressing "resend" at the same instant are the case a
    read-then-write check outside it would let through, and the whole point
    is that only ONE letter leaves.

    **The token is reused, not rotated**, unless the deployment sets
    ``INVITATION_ROTATE_TOKEN_ON_RESEND``. The reasoning is written out at
    that key in :mod:`stapel_workspaces.conf`; the short form is that the
    resend goes to the same mailbox as the original, so rotation buys no
    containment and costs the invitee a dead link in the letter they are
    most likely to click. Reversed from the pre-0.23 hardcoded rotation.

    ``expires_at`` restarts from now (``INVITATION_TTL_DAYS``) — a resent
    invitation the invitee cannot use before it expires again is not a
    resend. Reviving an EXPIRED invitation re-takes a seat, so the plan
    ceiling is re-counted here under :func:`lock_workspace` and
    :class:`~stapel_workspaces.entitlements.EntitlementDenied` is raised
    when it no longer fits. The view's own check answers the admin early;
    this one is what a batch of simultaneous resends has to pass.

    *actor* (optional; the view passes the caller) is re-checked for
    ``members.invite`` under the lock, raising :class:`ActorMandateLost`;
    ``None`` is a system resend.

    A phone invitation while ``WORKSPACES_PHONE_INVITATIONS`` is off raises
    :class:`PhoneInvitationsDisabled` before anything is written.
    """
    if invitation.phone:
        _refuse_phone_anchor()
    with transaction.atomic():
        # Workspace row first, invitation row second — the lock order every
        # seat/owner path in this module takes, so they queue instead of
        # deadlocking.
        workspace = lock_workspace(invitation.workspace_id)
        if workspace is None:
            raise ValueError("workspace is gone")
        _reverify_actor(workspace.pk, actor, "members.invite")
        locked = (
            WorkspaceInvitation.objects.select_for_update()
            .unresolved()
            .filter(pk=invitation.pk)
            .first()
        )
        if locked is None:
            raise ValueError("invitation is not pending")
        # A live invitation already holds its seat; a revived expired one
        # has to be given one back, and only if the plan still has it.
        if locked.status != InvitationStatus.PENDING:
            verdict = check_org_entitlement(
                workspace,
                ENT_MEMBERS_MAX,
                quantity=member_seats_quantity(workspace, additional=1),
            )
            if not verdict.allowed:
                raise EntitlementDenied(ENT_MEMBERS_MAX, verdict)
        remaining = resend_cooldown_remaining(locked)
        if remaining:
            raise InvitationResendCooldown(remaining)
        updated = ["expires_at", "last_sent_at"]
        if rotate_token_on_resend():
            locked.token = token_urlsafe(32)
            updated.append("token")
        locked.expires_at = timezone.now() + timedelta(
            days=workspaces_settings.INVITATION_TTL_DAYS
        )
        # Claim the window HERE, under the lock, not when the letter comes
        # back from the mailer: the send happens after this transaction
        # commits, and two admins pressing "resend" together would otherwise
        # both pass a check that reads a stamp neither has written yet. A
        # letter that never reaches the mailer still spends the window —
        # fail-closed is the only safe direction for a rate limit.
        locked.last_sent_at = timezone.now()
        locked.save(update_fields=updated)
    # Outside the row lock: delivery is best-effort and must not hold a
    # write lock open across a cross-service notification call. A resend is
    # a reminder, not a first invitation — its own notification type, so
    # the letter can say "you are being reminded" honestly.
    _send_invitation_notification(
        locked, notification_type=NOTIFICATION_INVITATION_REMINDER
    )
    return locked


@transaction.atomic
def decline_invitation(
    *, invitation: WorkspaceInvitation, user=None
) -> WorkspaceInvitation:
    """Mark a pending invitation as declined by the invitee.

    Decline ≠ revoke: this is the invitee's terminal "no" (the workspace's
    withdrawal is ``revoked_at``). Same row-lock discipline as accept — a
    single-use token must not race its own state transitions.

    *user* is OPTIONAL because the invitee usually has no account: declining
    rests on the invite token alone (see ``InvitationDeclineView``), and
    requiring a user here would have meant creating an account in order to
    refuse one. The audit line is then written with no actor — the transition
    is still recorded, against the invited address, which is the fact worth
    keeping; ``subject_email`` carries it either way.
    """
    locked = (
        WorkspaceInvitation.objects.select_for_update()
        .unresolved()
        .filter(pk=invitation.pk)
        .first()
    )
    if locked is None:
        raise ValueError("invitation is not pending")
    locked.declined_at = timezone.now()
    locked.save(update_fields=["declined_at"])
    record_audit(
        workspace=locked.workspace_id,
        action=AuditAction.INVITATION_DECLINED,
        actor=user,
        subject=user,
        subject_email=locked.email,
        role=locked.role,
        **_phone_audit(locked),
    )
    # Both letters, requested the same way the invitation's own letter is
    # (see the sibling call in resend): inside the transaction, best-effort,
    # never able to fail the refusal itself.
    _send_decline_notifications(locked)
    return locked


@transaction.atomic
def accept_invitation(*, invitation: WorkspaceInvitation, user) -> WorkspaceMember:
    # Lock the invitation row: a single-use token must not be consumable
    # twice by concurrent requests. The compare-and-set is the same
    # unresolved() as decline's — hand-written, it had lost the revoked_at
    # clause, so a revocation committing between the view's state check and
    # this lock lost the race and the invite was accepted anyway (0.10.0).
    # Workspace row first, invitation row second (see lock_workspace): the
    # seat this accept turns into a membership is counted under that lock,
    # so a batch of invitees accepting at the same instant cannot each read
    # the same last free seat and all take it.
    workspace = lock_workspace(invitation.workspace_id)
    if workspace is None:
        raise ValueError("workspace is gone")
    locked = (
        WorkspaceInvitation.objects.select_for_update()
        .unresolved()
        .filter(pk=invitation.pk)
        .first()
    )
    if locked is None:
        raise ValueError("invitation already used")
    # Entitlement seam (spec §D2): the seat ceiling is re-checked on accept —
    # the org's plan may have changed since the invite went out. The invite
    # itself is still pending here, i.e. already counted in the seat total
    # (additional=0). Re-accepting an existing membership adds no seat and
    # is never blocked. Degrades to allow without billing installed.
    already_member = WorkspaceMember.objects.filter(
        workspace_id=locked.workspace_id, user=user
    ).exists()
    if not already_member:
        verdict = check_org_entitlement(
            workspace,
            ENT_MEMBERS_MAX,
            quantity=member_seats_quantity(workspace),
        )
        if not verdict.allowed:
            raise EntitlementDenied(ENT_MEMBERS_MAX, verdict)
    locked.accepted_at = timezone.now()
    locked.save(update_fields=["accepted_at"])
    member, created = WorkspaceMember.objects.get_or_create(
        workspace=locked.workspace,
        user=user,
        # display_name_hint only applies on CREATE (get_or_create's
        # defaults never touch an existing row) — accepting an invitation a
        # second time (already_member above) must not clobber whatever name
        # the member already carries. This is the "don't lose the name
        # along the way" step: the hint typed into the invite modal survives all
        # the way to the membership row it becomes.
        defaults={
            "role": locked.role,
            "accepted_at": timezone.now(),
            "display_name_hint": locked.display_name_hint,
        },
    )
    # The org's first-login demands, applied to the joining account (#90).
    # Inside the transaction on purpose: if auth cannot be reached, the
    # whole acceptance rolls back rather than admitting somebody the org
    # said must clear a step first. The seam is only touched when the org
    # CONFIGURED policies — an org that never opened the security screen
    # is not coupled to auth's version by this line at all.
    apply_first_login_policies(
        user_id=user.pk,
        policies=security_settings_for(
            locked.workspace
        ).policies_for_invited_members(),
    )
    # The host's half of the same fact (0.41): what the inviter attached in
    # `payload` becomes the host's own rows HERE, in this transaction — a
    # refusal or a failure rolls the membership back with it. Called for an
    # existing member too (`created=False`): an invitation can carry new
    # host data for somebody who is already in.
    from .hooks import run_invitation_accept_hook

    run_invitation_accept_hook(
        invitation=locked, member=member, user=user, created=created
    )
    # TWO lines, not one: "this invitation was taken up" and "this person is
    # now in the organization" are separate facts the owner asked to track
    # separately, and they can come apart — a re-accept of an existing
    # membership is an acceptance that joins nobody.
    record_audit(
        workspace=locked.workspace,
        action=AuditAction.INVITATION_ACCEPTED,
        # The recipient is the actor here: nobody else can accept for them.
        actor=user,
        subject=user,
        subject_email=locked.email,
        role=locked.role,
        **_phone_audit(locked),
    )
    if not already_member:
        record_audit(
            workspace=locked.workspace,
            action=AuditAction.MEMBER_JOINED,
            actor=user,
            subject=user,
            subject_email=locked.email,
            role=member.role,
            invited_by=str(locked.invited_by_id) if locked.invited_by_id else None,
            **_phone_audit(locked),
        )
    # Subscribers must be idempotent (at-least-once delivery), so emitting
    # again for an already-existing membership is safe.
    emit(
        "workspace.member_joined",
        {
            "workspace_id": str(locked.workspace_id),
            "user_id": str(user.pk),
            "role": str(member.role),
        },
    )
    # A negative membership lookup may be cached cross-service; drop it.
    invalidate_membership_cache(locked.workspace_id, user.pk, absence_is_normal=True)
    workspace_member_changed.send(
        sender=WorkspaceMember,
        workspace=locked.workspace,
        user=user,
        role=member.role,
        action="added",
    )
    return member


@transaction.atomic
def change_member_role(
    *, member: WorkspaceMember, new_role: str, actor, reverify_actor: bool = False
):
    """Write a member's new role with the last-owner invariant held.

    "Is there another owner" is answered INSIDE the workspace lock and
    immediately before the write, because the answer is only true until
    somebody else commits. Two admins demoting the two remaining owners at
    the same moment each read "yes, one other owner exists" outside a lock,
    and the workspace ended up with none — an organization nobody can
    administer, recoverable only by hand in the database.

    Raises :class:`LastOwnerError` when this write would take the last
    owner away, and ``WorkspaceMember.DoesNotExist`` when the row (or the
    workspace) went away first. With ``reverify_actor=True`` (the library's
    door) raises :class:`ActorMandateLost` when *actor* no longer holds
    ``members.role.change``, the owner-only gate, or the rank for both
    roles once the lock is taken. Returns the saved member.
    """
    if lock_workspace(member.workspace_id) is None:
        raise WorkspaceMember.DoesNotExist("workspace is gone")
    locked = (
        WorkspaceMember.objects.select_for_update()
        .select_related("workspace", "user")
        .filter(pk=member.pk)
        .first()
    )
    if locked is None:
        raise WorkspaceMember.DoesNotExist("member is gone")
    if reverify_actor:
        mandate = _reverify_actor(
            locked.workspace_id,
            actor,
            "members.role.change",
            owner=Role.OWNER in (new_role, locked.role),
        )
        _reverify_rank(mandate, new_role, locked.role)
    if locked.role == Role.OWNER and new_role != Role.OWNER:
        _assert_another_owner(locked)
    old_role = locked.role
    locked.role = new_role
    locked.save(update_fields=["role"])
    # Transactional outbox: leaves iff this transaction commits.
    # Cross-service consumers (e.g. a rooms service re-evaluating a
    # participant's rights) get the new role's capability grants inline
    # (spec §A4).
    emit(
        EVENT_WORKSPACE_MEMBER_ROLE_CHANGED,
        {
            "workspace_id": str(locked.workspace_id),
            "user_id": str(locked.user_id),
            "old_role": str(old_role),
            "new_role": str(locked.role),
            "capabilities": capabilities_for(locked.role),
        },
    )
    record_audit(
        workspace=locked.workspace_id,
        action=AuditAction.MEMBER_ROLE_CHANGED,
        actor=actor,
        subject=locked.user_id,
        role=locked.role,
        old_role=str(old_role),
        new_role=str(locked.role),
    )
    return locked


@transaction.atomic
def remove_member(*, member: WorkspaceMember, actor, reverify_actor: bool = False):
    """Delete a membership with the last-owner invariant held.

    The serialized twin of :func:`change_member_role` — same lock, same
    re-read, same reason: a removal and a demotion racing each other are
    two writes that were each valid against a workspace that no longer
    existed by the time they landed.

    Raises :class:`LastOwnerError` / ``WorkspaceMember.DoesNotExist``. With
    ``reverify_actor=True`` (the library's door) raises
    :class:`ActorMandateLost` when *actor* no longer holds
    ``members.remove`` (the owner-only gate for an owner, the rank over the
    member's role) once the lock is taken; a member removing their own row
    (leaving) needs no mandate. Returns ``(workspace, user, role)`` of the
    membership that was removed.
    """
    if lock_workspace(member.workspace_id) is None:
        raise WorkspaceMember.DoesNotExist("workspace is gone")
    locked = (
        WorkspaceMember.objects.select_for_update()
        .select_related("workspace", "user")
        .filter(pk=member.pk)
        .first()
    )
    if locked is None:
        raise WorkspaceMember.DoesNotExist("member is gone")
    if reverify_actor and str(getattr(actor, "pk", actor)) != str(locked.user_id):
        mandate = _reverify_actor(
            locked.workspace_id,
            actor,
            "members.remove",
            owner=locked.role == Role.OWNER,
        )
        _reverify_rank(mandate, locked.role)
    if locked.role == Role.OWNER:
        _assert_another_owner(locked)
    workspace = locked.workspace
    removed_user = locked.user
    removed_role = locked.role
    locked.delete()
    # The trace "was removed here" (0.41) — read by access_states() so a
    # client can say "your access was closed" instead of "join us". Leaving
    # on one's own leaves none, and clears a trace an earlier removal left
    # (the account came back since, so that removal is no longer its state).
    actor_id = getattr(actor, "pk", actor)
    if actor_id is not None and str(actor_id) != str(removed_user.pk):
        WorkspaceMemberRemoval.objects.update_or_create(
            workspace=workspace,
            user=removed_user,
            defaults={
                "removed_by_id": actor_id,
                "removed_at": timezone.now(),
            },
        )
    else:
        WorkspaceMemberRemoval.objects.filter(
            workspace=workspace, user=removed_user
        ).delete()
    # Transactional outbox: leaves iff this transaction commits. The
    # cross-service kick signal (spec §A4) — e.g. a rooms service
    # disconnects the user from an ongoing call.
    emit(
        EVENT_WORKSPACE_MEMBER_REMOVED,
        {
            "workspace_id": str(workspace.id),
            "user_id": str(removed_user.pk),
            "role": str(removed_role),
            "removed_by": str(getattr(actor, "pk", actor)),
        },
    )
    # The row is gone; the record of its going is not. An audit written
    # outside this transaction could survive a rollback and claim a removal
    # that never happened.
    record_audit(
        workspace=workspace,
        action=AuditAction.MEMBER_REMOVED,
        actor=actor,
        subject=removed_user,
        subject_email=getattr(removed_user, "email", "") or "",
        role=removed_role,
    )
    return workspace, removed_user, removed_role


def _assert_another_owner(member: WorkspaceMember) -> None:
    """Raise :class:`LastOwnerError` unless a second owner survives *member*.

    Counted under the caller's workspace lock, never before it.
    """
    others = (
        WorkspaceMember.objects.select_for_update()
        .filter(workspace_id=member.workspace_id, role=Role.OWNER)
        .exclude(pk=member.pk)
        .exists()
    )
    if not others:
        raise LastOwnerError("the last owner cannot be demoted or removed")


# ---------------------------------------------------------------------------
# Security hardening (org-program spec §C1-C3, Wave 3)
# ---------------------------------------------------------------------------

#: comm Functions owned by stapel-auth (>= 0.12).
PROVISION_USER = "auth.provision_user"
MFA_STATUS = "auth.mfa_status"

#: comm Function owned by stapel-auth (>= 0.17): raises first-login
#: policies on an EXISTING account (#90).
APPLY_FIRST_LOGIN_POLICIES = "auth.apply_first_login_policies"


def apply_first_login_policies(*, user_id, policies) -> list:
    """Demand the org's first-login steps of an account it just admitted (#90).

    A no-op — and, importantly, NOT a comm call at all — when *policies* is
    empty. That is the ordinary case: an org that never opened the security
    screen configures nothing, so this line does not couple its invitation
    flow to auth's version or availability.

    When the org DID configure policies the call is made and its failures
    are NOT swallowed. ``FunctionNotRegistered`` /
    ``FunctionRouteNotConfigured`` propagate to the caller, which maps them
    to an honest 503 — the org stated a precondition for admission, and a
    seam that cannot honour it must refuse the admission rather than let
    somebody in unhardened. The opposite choice (best-effort, log and
    continue) is the shape every "security control that silently stopped
    running" incident has.

    Returns the policies auth actually raised (a subset: one already
    outstanding, or an ``mfa_enroll`` against an account that already
    carries a strong factor, is not raised again).
    """
    if not policies:
        return []
    result = call(
        APPLY_FIRST_LOGIN_POLICIES,
        {"user_id": str(user_id), "policies": list(policies)},
    ) or {}
    if result.get("error"):
        # auth refused structurally (unknown account, malformed set). The
        # membership must not stand on a precondition that never landed.
        raise ProvisionError(result["error"])
    return result.get("applied") or []


class ProvisionError(Exception):
    """An auth comm Function answered with a structured failure.

    ``error_key`` is auth's canonical error key, passed through verbatim to
    the HTTP caller (``error.409.username_taken`` /
    ``error.400.username_namespace_invalid`` / ``error.400.bad_request`` /
    ``error.404.not_found``) — the view derives the HTTP status from the
    key itself.

    Raised by :func:`provision_member` (``auth.provision_user``) and by
    :func:`apply_first_login_policies`
    (``auth.apply_first_login_policies``, #90). The name is historical; the
    meaning is "auth said no, in its own vocabulary, and the answer is the
    caller's to render".
    """

    def __init__(self, error_key: str):
        self.error_key = error_key
        super().__init__(error_key)


def merge_settings_patch(current: dict | None, patch: dict) -> dict:
    """The settings a PATCH leaves behind: keys merge, they never vanish.

    Top-level keys of *patch* replace the stored ones; a key sent as ``None``
    is removed; a key not sent is kept. The ``security`` block merges one
    level deeper by the same rule, so ``{"security": {"require_mfa": true}}``
    keeps the stored provisioning policies. Replacing the whole JSON with
    the request body let ``{"theme": "dark"}`` erase ``require_mfa``.
    """
    merged = dict(current or {})
    for key, value in (patch or {}).items():
        if value is None:
            merged.pop(key, None)
        elif (
            key == "security"
            and isinstance(value, dict)
            and isinstance(merged.get("security"), dict)
        ):
            block = dict(merged["security"])
            for sub, sub_value in value.items():
                if sub_value is None:
                    block.pop(sub, None)
                else:
                    block[sub] = sub_value
            merged["security"] = block
        else:
            merged[key] = value
    return merged


def security_settings_for(workspace: Workspace) -> WorkspaceSecuritySettings:
    """Typed view of ``Workspace.settings["security"]`` (safe defaults)."""
    return WorkspaceSecuritySettings.from_settings(workspace.settings)


def record_security_settings_change(*, workspace: Workspace, actor, before, after) -> dict:
    """Journal a change of ``settings.security``: ``{key: [before, after]}``.

    *before* / *after* are the stored blocks (``None`` when absent); a key
    missing on one side is ``None`` there. Nothing is emitted and nothing is
    revoked — the line is the record. Returns the changed keys.
    """
    before = before if isinstance(before, dict) else {}
    after = after if isinstance(after, dict) else {}
    changed = {
        key: [before.get(key), after.get(key)]
        for key in sorted(set(before) | set(after))
        if before.get(key) != after.get(key)
    }
    if changed:
        record_audit(
            workspace=workspace,
            action=AuditAction.SECURITY_SETTINGS_CHANGED,
            actor=actor,
            changed=changed,
        )
    return changed


def user_workspace_memberships(user_id) -> list:
    """The memberships behind a user's own workspace list (``GET /``).

    Active (accepted, not suspended) in a workspace that is not soft-deleted,
    most recently accessed first — one query, ``workspace`` joined. The list
    endpoint and ``workspaces.user_workspaces`` both read it, so the two can
    never list different workspaces.
    """
    if not user_id:
        return []
    try:
        rows = list(
            WorkspaceMember.objects.active()
            .filter(user_id=user_id, workspace__deleted_at__isnull=True)
            .select_related("workspace")
            .order_by("-last_accessed_at", "-invited_at")
        )
    except (ValueError, TypeError, ValidationError):
        return []
    return rows


def connectors_allowed_for(workspace) -> bool:
    """The workspace's ``settings.security.connectors_allowed``, resolved.

    Takes a :class:`Workspace` (no query) or an id (one query). An id that
    names no live workspace answers ``True``: there is no switch to read, and
    every answer that carries this field for such an id is already a
    non-member verdict.
    """
    if isinstance(workspace, Workspace):
        return security_settings_for(workspace).connectors_allowed
    try:
        found = (
            Workspace.objects.filter(id=workspace, deleted_at__isnull=True)
            .values_list("settings", flat=True)
            .first()
        )
    except (ValueError, TypeError, ValidationError):
        return True
    # No row (or a row without settings) parses to the default: true.
    return WorkspaceSecuritySettings.from_settings(found).connectors_allowed


#: Namespace for the derived provisioning operation id — retrying the same
#: username in the same workspace IS the same operation, so a client that
#: never learned about idempotency keys still gets idempotency.
PROVISION_NAMESPACE = uuid.UUID("6f9b5c1e-2f43-4a0c-9a5f-4a2f5f36f6f1")


def _open_provision_operation(*, workspace, username, credits, operation_id=None):
    """Find or start the saga row for this provisioning attempt."""
    key = str(
        operation_id
        or uuid.uuid5(PROVISION_NAMESPACE, f"{workspace.pk}:{username}")
    )
    operation, _ = WorkspaceProvisionOperation.objects.get_or_create(
        workspace=workspace,
        operation_id=key,
        defaults={"username": username, "credits": credits},
    )
    return operation


#: States from which a further call is a NEW attempt rather than a resume.
_PROVISION_SETTLED = (
    ProvisionState.COMPENSATING,
    ProvisionState.COMPENSATED,
    ProvisionState.FAILED,
)


def _advance_provision(operation, state, *, user_id=None, credits_to_refund=None):
    """Move the saga forward and say so in the same write."""
    operation.state = state
    fields = ["state"]
    if user_id is not None:
        operation.user_id = user_id
        fields.append("user_id")
    if credits_to_refund is not None:
        operation.credits_to_refund = credits_to_refund
        fields.append("credits_to_refund")
    operation.save(update_fields=fields)


def _compensate_provision(operation, *, reason: str) -> None:
    """Undo what this operation paid for, or record that it could not be.

    Never raises: it runs on the failure path, and a compensation that
    explodes would replace one lost charge with a lost error message. What
    it cannot refund it leaves as ``compensating`` with the amount on the
    row — the state ``reconcile_provision_operations`` looks for.
    """
    operation.last_error = reason[:2000]
    if not operation.credits_to_refund:
        operation.state = ProvisionState.FAILED
        operation.save(update_fields=["state", "last_error"])
        return
    refunded = refund_provision_credits(
        operation.workspace,
        operation_id=operation.operation_id,
        credits=operation.credits_to_refund,
        reason=reason,
    )
    if refunded:
        operation.credits_to_refund = 0
        operation.state = ProvisionState.COMPENSATED
    else:
        operation.state = ProvisionState.COMPENSATING
    operation.save(update_fields=["state", "last_error", "credits_to_refund"])


def reconcile_provision_operations(*, limit: int = 100) -> list:
    """Retry the refunds that could not be made when they were owed.

    The scheduled half of the saga's compensation
    (``manage.py reconcile_provisioning``). Idempotent: the refund carries
    a per-operation idempotency key, and a row whose debt is settled leaves
    the queue.

    Returns the operations it settled.
    """
    owed = WorkspaceProvisionOperation.objects.filter(
        state=ProvisionState.COMPENSATING
    ).select_related("workspace")[:limit]
    settled = []
    for operation in owed:
        if refund_provision_credits(
            operation.workspace,
            operation_id=operation.operation_id,
            credits=operation.credits_to_refund,
            reason=operation.last_error or "reconciliation",
        ):
            operation.credits_to_refund = 0
            operation.state = ProvisionState.COMPENSATED
            operation.save(update_fields=["credits_to_refund", "state"])
            settled.append(operation)
    return settled


def provision_member(
    *,
    workspace: Workspace,
    username_local: str,
    role: str,
    provisioned_by,
    password: str | None = None,
    display_name: str | None = None,
    email: str | None = None,
    operation_id: str | None = None,
    reverify_actor: bool = False,
):
    """Create an org-provisioned (synthetic) member (org-program spec §C1).

    A SAGA with a stable operation id, not a straight line (WORK-03).
    Provisioning spends money in billing, mints an account in auth and
    writes a membership here; there is no transaction across the three, so
    every step records where it got to on a
    :class:`~stapel_workspaces.models.WorkspaceProvisionOperation` row:

    ``started`` → debit (``charged``) → ``auth.provision_user``
    (``account_created``) → membership + emit (``completed``).

    * **Replay is free.** The operation id defaults to
      ``uuid5(workspace, username)``, so pressing the button again after a
      timeout is the SAME operation: a completed one answers with the
      member it already made (and no password — that was handed over
      once), and an interrupted one resumes without a second charge, since
      the debit carries the same idempotency key.
    * **Failure compensates.** A failure after the charge tries the refund
      (``entitlements.refund_provision_credits``) and, when billing cannot
      take it, keeps the debt on the row as ``compensating`` for
      ``manage.py reconcile_provisioning``. The orphan charge the audit
      found is now a queue with a number in it.
    * **An orphan account is findable.** ``user_id`` is written as soon as
      auth mints the account, so a membership that never landed leaves a
      row naming exactly what to clean up. Deleting it needs an auth-side
      seam this module does not have; the record is the half that is ours.

    Credentials delivery (the email nuance, spec §C1): a synthetic account
    normally has NO email — the ``workspace.provisioned_account`` letter is
    skipped and the server-generated password is returned to the
    provisioning admin in the API response, exactly once
    (``generated_password``). When the optional ``email`` IS passed the
    letter goes there — with the username, workspace and login URL, and
    WITHOUT the password unless the deployment sets
    ``STAPEL_WORKSPACES["PROVISION_EMAIL_INITIAL_PASSWORD"]``: a credential
    mailed in cleartext outlives its one use by the life of the mailbox.
    It never rides any event payload and is never logged.

    Returns ``(member, username, generated_password | None)``.
    Raises :class:`ProvisionError` on a structured auth failure and lets
    comm wiring errors (auth not installed/routed) propagate — the view
    maps them to 503, this seam never degrades to allow.
    """
    from django.contrib.auth import get_user_model

    username = f"{workspace.slug}/{username_local}"
    credits = int(workspaces_settings.PROVISION_USER_CREDITS or 0)
    operation = _open_provision_operation(
        workspace=workspace,
        username=username,
        credits=credits,
        operation_id=operation_id,
    )
    if operation.state == ProvisionState.COMPLETED:
        # A replay of a finished operation. The password is deliberately
        # NOT re-issued: it was delivered once, and minting a second answer
        # here would mean either storing it or resetting the account.
        member = WorkspaceMember.objects.filter(
            workspace=workspace, user_id=operation.user_id
        ).first()
        if member is not None:
            return member, operation.username, None
    if operation.state in _PROVISION_SETTLED:
        # A previous attempt failed and was compensated. This is a NEW
        # attempt of the same operation: same id (so the account and the
        # membership stay unique), fresh attempt number (so the charge for
        # it is a fresh charge and not a duplicate billing must dedupe).
        operation.attempt += 1
        operation.state = ProvisionState.STARTED
        operation.save(update_fields=["attempt", "state"])

    if credits > 0 and operation.state == ProvisionState.STARTED:
        debit_provision_credits(
            workspace,
            provision_id=f"{operation.operation_id}:{operation.attempt}",
            username=username,
            credits=credits,
        )
        _advance_provision(
            operation,
            ProvisionState.CHARGED,
            credits_to_refund=operation.credits_to_refund + credits,
        )

    payload: dict = {
        # A SET of independent demands since auth 0.17 (#90): the old
        # singular `first_login_policy` made the two mutually exclusive at
        # the payload, so an org could not require a password rotation AND
        # a second factor. Nothing downstream ever needed them to be
        # alternatives.
        "username": username,
        "first_login_policies": security_settings_for(
            workspace
        ).provisioned_user_policies,
    }
    if password:
        payload["password"] = password
    if display_name:
        payload["display_name"] = display_name
    if email:
        payload["email"] = email
    if operation.user_id is None:
        try:
            result = call(PROVISION_USER, payload) or {}
        except Exception as exc:
            _compensate_provision(operation, reason=f"{type(exc).__name__}: {exc}")
            raise
        if result.get("error"):
            _compensate_provision(operation, reason=result["error"])
            raise ProvisionError(result["error"])
        user_id = result["user_id"]
        generated_password = result.get("generated_password")
        _advance_provision(
            operation, ProvisionState.ACCOUNT_CREATED, user_id=user_id
        )
    else:
        # Resuming an operation whose account already exists: auth minted it
        # on an attempt that then failed, and asking again would collide
        # with its own username — the retry finishes the orphan instead of
        # tripping over it. No password: auth issued one, once.
        user_id = operation.user_id
        generated_password = None

    try:
        member = _complete_provision(
            operation=operation,
            workspace=workspace,
            user_id=user_id,
            role=role,
            provisioned_by=provisioned_by,
            display_name=display_name,
            reverify_actor=reverify_actor,
        )
    except Exception as exc:
        _compensate_provision(operation, reason=f"{type(exc).__name__}: {exc}")
        raise
    invalidate_membership_cache(workspace.id, user_id, absence_is_normal=True)
    user = get_user_model().objects.filter(pk=user_id).first()
    if user is not None:
        workspace_member_changed.send(
            sender=WorkspaceMember,
            workspace=workspace,
            user=user,
            role=role,
            action="added",
        )
    if email:
        _send_provisioned_account_notification(
            workspace=workspace,
            username=username,
            email=email,
            initial_password=(
                generated_password if email_initial_password() else None
            ),
        )
    return member, username, generated_password


def _complete_provision(
    *, operation, workspace, user_id, role, provisioned_by, display_name,
    reverify_actor=False,
):
    """The membership half of the saga: seat, row, emit, audit, one commit."""
    with transaction.atomic():
        # A provisioned member takes a seat like any other, so the seat is
        # reserved under the workspace lock (WORK-02) — provisioning used
        # to bypass the members.max ceiling entirely, which made it the
        # cheapest way for an org to grow past the plan it pays for.
        locked = lock_workspace(workspace)
        if locked is None:
            from .errors import ERR_404_WORKSPACE_NOT_FOUND

            raise ProvisionError(ERR_404_WORKSPACE_NOT_FOUND)
        # The provisioner's mandate at the moment of the write (the
        # library's door opts in); losing it fails this step like any
        # other, and the saga compensates.
        if reverify_actor:
            _reverify_rank(
                _reverify_actor(locked.pk, provisioned_by, "members.provision"), role
            )
        verdict = check_org_entitlement(
            locked,
            ENT_MEMBERS_MAX,
            quantity=member_seats_quantity(locked, additional=1),
        )
        if not verdict.allowed:
            raise EntitlementDenied(ENT_MEMBERS_MAX, verdict)
        member = WorkspaceMember.objects.create(
            workspace=workspace,
            user_id=user_id,
            role=role,
            invited_by=provisioned_by,
            accepted_at=timezone.now(),
            provisioned=True,
            # Same name-hint treatment as an invitation (see
            # WorkspaceMember.display_name_hint) — the admin already typed
            # this name once for auth.provision_user above; showing it in
            # the member list too costs nothing extra.
            display_name_hint=(display_name or "").strip(),
        )
        # Transactional outbox: leaves iff this transaction commits. The
        # audit/metering signal for the provisioning action — no
        # credential material ever rides it.
        emit(
            EVENT_WORKSPACE_MEMBER_PROVISIONED,
            {
                "workspace_id": str(workspace.id),
                "user_id": str(user_id),
                "role": str(role),
                "provisioned_by": str(provisioned_by.pk),
            },
        )
        record_audit(
            workspace=workspace,
            action=AuditAction.MEMBER_PROVISIONED,
            actor=provisioned_by,
            subject=user_id,
            role=role,
        )
        operation.state = ProvisionState.COMPLETED
        operation.user_id = user_id
        operation.credits_to_refund = 0
        operation.last_error = ""
        operation.save(
            update_fields=["state", "user_id", "credits_to_refund", "last_error"]
        )
    return member


def _send_provisioned_account_notification(
    *, workspace: Workspace, username: str, email: str, initial_password: str | None
) -> None:
    """Deliver the workspace.provisioned_account credentials letter.

    Only called when the provisioning request carried an email anchor (the
    account is targeted by that address directly — the user has no contact
    records anywhere yet). ``initial_password`` is embedded only when the
    server generated it (the otp_code secret-in-email precedent); an
    admin-chosen password is communicated out-of-band by the admin.
    Best-effort, like every notification here: a delivery hiccup must not
    roll back a provisioned account.
    """
    try:
        from stapel_core.notifications import request_notification

        variables = {
            "workspace_name": workspace.name,
            "username": username,
            "login_url": _frontend_url("/login"),
        }
        if initial_password:
            variables["initial_password"] = initial_password
        request_notification(
            "workspace.provisioned_account",
            variables=variables,
            source_service="workspaces",
            email=email,
        )
    except Exception:
        logger.exception(
            "failed to request provisioned-account notification for %s in %s",
            username.partition("/")[0],
            workspace.pk,
        )


#: comm Function owned by stapel-auth (>= 0.18): resets an account's
#: password on an administrator's order (#110).
ADMIN_RESET_PASSWORD = "auth.admin_reset_password"


def _lock_password_reset_target(workspace, member, actor) -> WorkspaceMember:
    """Lock the workspace and the target, and re-check *actor*'s mandate on it."""
    from .errors import ERR_404_MEMBER_NOT_FOUND, ERR_404_WORKSPACE_NOT_FOUND

    if lock_workspace(workspace) is None:
        raise ProvisionError(ERR_404_WORKSPACE_NOT_FOUND)
    target = (
        WorkspaceMember.objects.select_for_update()
        .filter(pk=member.pk, workspace_id=getattr(workspace, "pk", workspace))
        .first()
    )
    if target is None:
        raise ProvisionError(ERR_404_MEMBER_NOT_FOUND)
    mandate = _reverify_actor(
        target.workspace_id,
        actor,
        "members.password.reset",
        owner=target.role == Role.OWNER,
    )
    _reverify_rank(mandate, target.role)
    return target


def reset_member_password(
    *,
    workspace: Workspace,
    member: WorkspaceMember,
    reset_by,
    password: str | None = None,
    reason: str | None = None,
    reverify_actor: bool = False,
):
    """Reset a member's password on the organization's order (#110).

    With ``reverify_actor=True`` (the library's door) the auth call is made
    under :func:`lock_workspace`, after re-checking *reset_by*'s
    ``members.password.reset``, the owner-only gate for an owner target and
    the rank over the target's role (:class:`ActorMandateLost`); the lock
    is held across that one call, so a concurrent removal or demotion of
    the actor waits for it instead of landing in between.

    The credential work is auth's (``auth.admin_reset_password``): it
    replaces the password, kills the member's live sessions, raises the
    first-login demands and writes the actor onto its own audit row. This
    function owns the ORG half — which policies, which event, and telling
    the member it happened.

    **Which policies.** Defaults to the workspace's own
    ``provisioned_user_policies`` (#90), which itself defaults to
    ``password_change``. An admin-set password is known to somebody other
    than the account's owner, so it must stop working at its first use;
    an org that wants to suppress that says so with an explicit empty
    list, and that shows up in the audit row rather than in nobody's
    memory.

    **The member is told.** A password reset is exactly the event an
    account-takeover looks like, so it is never silent: a
    ``workspace.member_password_reset`` letter goes to the member,
    naming the workspace and the admin who did it. Best-effort like every
    notification here — a delivery hiccup must not roll back a completed
    credential change, and the return value reports honestly whether a
    channel existed at all.

    The letter deliberately does **not** carry the new password. Unlike a
    provisioned account (which has no other way in and gets its
    credentials mailed), a reset target already exists and may well have a
    self-service recovery path; the admin who ordered the reset holds the
    password and hands it over out of band. The letter's job is the
    security signal — "this happened, and here is who did it" — which is
    worth nothing if the same message also contains the credential.

    Returns ``(generated_password | None, sessions_revoked, policies_applied,
    notified)``. Raises :class:`ProvisionError` on a structured auth
    failure (unknown account, privileged target, rejected password) and
    lets comm wiring errors propagate — the view maps them to 503, this
    seam never degrades to "reported success".
    """
    # The server decides, never the request: the workspace's own policies,
    # and always the forced change — a password the admin knows has to stop
    # working at its first use, even if the org turned that off for fresh
    # provisioning.
    first_login_policies = list(
        security_settings_for(workspace).provisioned_user_policies
    )
    if "password_change" not in first_login_policies:
        first_login_policies.insert(0, "password_change")
    payload: dict = {
        "user_id": str(member.user_id),
        "first_login_policies": list(first_login_policies),
        "actor_id": str(reset_by.pk),
    }
    if password:
        payload["password"] = password
    if reason:
        payload["reason"] = reason
    if reverify_actor:
        with transaction.atomic():
            member = _lock_password_reset_target(workspace, member, reset_by)
            result = call(ADMIN_RESET_PASSWORD, payload) or {}
    else:
        result = call(ADMIN_RESET_PASSWORD, payload) or {}
    if result.get("error"):
        raise ProvisionError(result["error"])

    generated = result.get("generated_password")
    sessions_revoked = int(result.get("sessions_revoked") or 0)
    applied = list(result.get("first_login_policies_applied") or [])

    # Transactional outbox: the org-side audit record of the action. Auth
    # has its own row; this one is what a workspace-scoped activity log
    # reads. No credential material rides it, ever.
    with transaction.atomic():
        emit(
            EVENT_WORKSPACE_MEMBER_PASSWORD_RESET,
            {
                "workspace_id": str(workspace.id),
                "user_id": str(member.user_id),
                "role": str(member.role),
                "reset_by": str(reset_by.pk),
                "sessions_revoked": sessions_revoked,
            },
        )
    notified = _send_password_reset_notification(
        workspace=workspace, member=member, reset_by=reset_by
    )
    return generated, sessions_revoked, applied, notified


def _send_password_reset_notification(
    *, workspace: Workspace, member: WorkspaceMember, reset_by
) -> bool:
    """Tell the member their password was reset, and by whom.

    Targeted by ``user_id`` rather than an address: the notifications
    service owns contact resolution, and an org-provisioned member may
    have no email at all. Returns whether a notification was accepted —
    ``False`` means nobody could be reached and the admin is the only
    channel left.

    Never carries the new password (see :func:`reset_member_password`).
    """
    try:
        from stapel_core.notifications import request_notification

        actor = reset_by
        actor_name = (
            (actor.get_full_name() or "").strip()
            or actor.username
            or actor.email
            or ""
        )
        return bool(
            request_notification(
                "workspace.member_password_reset",
                variables={
                    "workspace_name": workspace.name,
                    "actor_name": actor_name,
                    "login_url": _frontend_url("/login"),
                },
                source_service="workspaces",
                user_id=str(member.user_id),
            )
        )
    except Exception:
        logger.exception(
            "failed to request password-reset notification for member %s in %s",
            member.pk,
            workspace.pk,
        )
        return False


def suspend_member(
    member: WorkspaceMember, *, reason: str, notify: bool = True
) -> bool:
    """Suspend a membership (org-program spec §C3). Idempotent.

    Not removal: the row and the role stay, but the membership stops
    counting for every access check (permissions/functions/internal API all
    filter on ``suspended_at IS NULL``). Emits
    ``workspace.member_suspended``, drops the cross-service membership
    cache entry and (for the canonical ``no_mfa`` reason, unless ``notify``
    is off) sends the ``workspace.mfa_suspension`` letter.

    Returns True when the member was suspended by this call, False for an
    already-suspended member (at-least-once event delivery safe).
    """
    if member.suspended_at is not None:
        return False
    member.suspended_at = timezone.now()
    member.suspension_reason = reason
    with transaction.atomic():
        member.save(update_fields=["suspended_at", "suspension_reason"])
        # Transactional outbox: leaves iff this transaction commits. The
        # cross-service "revoke live access" signal, like member_removed.
        emit(
            EVENT_WORKSPACE_MEMBER_SUSPENDED,
            {
                "workspace_id": str(member.workspace_id),
                "user_id": str(member.user_id),
                "role": str(member.role),
                "reason": reason,
            },
        )
        # No actor: a suspension is applied by a POLICY (the require-MFA
        # sweep, the deactivation consumer), not by a person clicking. A
        # named actor here would be an invention.
        record_audit(
            workspace=member.workspace_id,
            action=AuditAction.MEMBER_SUSPENDED,
            subject=member.user_id,
            role=member.role,
            reason=reason,
        )
    # Other services cache membership lookups — drop the now-stale entry.
    invalidate_membership_cache(member.workspace_id, member.user_id, absence_is_normal=True)
    workspace_member_changed.send(
        sender=WorkspaceMember,
        workspace=member.workspace,
        user=member.user,
        role=member.role,
        action="suspended",
    )
    if notify and reason == SUSPENSION_NO_MFA:
        _send_mfa_notification(
            member,
            "workspace.mfa_suspension",
            {
                "workspace_name": member.workspace.name,
                "security_url": _frontend_url("/settings/security"),
            },
        )
    return True


def unsuspend_member(member: WorkspaceMember, *, notify: bool = True) -> bool:
    """Lift a membership suspension (org-program spec §C3). Idempotent.

    Emits ``workspace.member_unsuspended`` (with the lifted reason), drops
    the membership cache entry and (for the ``no_mfa`` reason, unless
    ``notify`` is off — the policy-off sweep suppresses it: its wording is
    "you enabled 2FA", wrong for that path) sends the
    ``workspace.mfa_restored`` letter.
    """
    if member.suspended_at is None:
        return False
    lifted_reason = member.suspension_reason
    member.suspended_at = None
    member.suspension_reason = ""
    with transaction.atomic():
        member.save(update_fields=["suspended_at", "suspension_reason"])
        record_audit(
            workspace=member.workspace_id,
            action=AuditAction.MEMBER_UNSUSPENDED,
            subject=member.user_id,
            role=member.role,
            reason=lifted_reason,
        )
        emit(
            EVENT_WORKSPACE_MEMBER_UNSUSPENDED,
            {
                "workspace_id": str(member.workspace_id),
                "user_id": str(member.user_id),
                "role": str(member.role),
                "reason": lifted_reason,
            },
        )
    invalidate_membership_cache(member.workspace_id, member.user_id, absence_is_normal=True)
    workspace_member_changed.send(
        sender=WorkspaceMember,
        workspace=member.workspace,
        user=member.user,
        role=member.role,
        action="unsuspended",
    )
    if notify and lifted_reason == SUSPENSION_NO_MFA:
        _send_mfa_notification(
            member,
            "workspace.mfa_restored",
            {
                "workspace_name": member.workspace.name,
                "workspace_url": _frontend_url(
                    f"/workspaces/{member.workspace.slug}"
                ),
            },
        )
    return True


def _send_mfa_notification(
    member: WorkspaceMember, notification_type: str, variables: dict
) -> None:
    """Best-effort mfa_suspension / mfa_restored letter to the member."""
    try:
        from stapel_core.notifications import request_notification

        request_notification(
            notification_type,
            user_id=str(member.user_id),
            variables=variables,
            source_service="workspaces",
        )
    except Exception:
        logger.exception(
            "failed to request %s notification for member %s",
            notification_type,
            member.pk,
        )


def mfa_enforcement_for(workspace: Workspace) -> WorkspaceMFAEnforcement:
    """The workspace's enforcement record, created ``pending`` if absent.

    Reading it is how any surface answers "is MFA actually enforced here" —
    the settings flag only says somebody asked for it.
    """
    record, _ = WorkspaceMFAEnforcement.objects.get_or_create(workspace=workspace)
    return record


def record_member_mfa(member: WorkspaceMember, *, compliant: bool) -> None:
    """Persist one member's compliance answer and act on it.

    Compliance is stored per member (``mfa_compliant`` / ``mfa_verified_at``)
    rather than inferred from "not suspended": a member nobody ever asked
    about and a member auth confirmed look identical from the suspension
    column, and telling them apart is the whole of WORK-01.
    """
    member.mfa_compliant = compliant
    member.mfa_verified_at = timezone.now()
    member.save(update_fields=["mfa_compliant", "mfa_verified_at"])
    if not compliant:
        suspend_member(member, reason=SUSPENSION_NO_MFA)


def verify_member_mfa(member: WorkspaceMember) -> bool | None:
    """Ask ``auth.mfa_status`` about one member and record the answer.

    Returns True/False as auth answered, or ``None`` when auth could not be
    reached — the honest third value the old sweep collapsed into "carry
    on". A None never marks the member compliant, so the admission gate
    keeps refusing until somebody gets a real answer.
    """
    try:
        status = call(MFA_STATUS, {"user_id": str(member.user_id)}) or {}
    except (
        FunctionNotRegistered,
        FunctionRouteNotConfigured,
        FunctionCallError,
    ) as exc:
        logger.warning(
            "auth.mfa_status unavailable (%s) — member %s stays unverified",
            exc,
            member.pk,
        )
        return None
    compliant = bool(status.get("has_strong_mfa"))
    record_member_mfa(member, compliant=compliant)
    return compliant


def enforce_require_mfa(workspace: Workspace) -> WorkspaceMFAEnforcement:
    """Sweep the workspace's members and record how far enforcement got.

    Asks ``auth.mfa_status`` for every active member, suspends those
    without a strong factor (reason ``no_mfa``, emit + letter) and writes
    what happened to :class:`~stapel_workspaces.models.WorkspaceMFAEnforcement`:
    ``enforced`` only when every member answered, ``failed`` (with
    ``last_error``) when auth broke, ``enforcing`` when coverage is
    otherwise incomplete.

    An auth outage no longer ends the sweep — the remaining members are
    still attempted, because one unreachable call is not a reason to leave
    the rest of the organization unexamined. It also no longer ends in
    silence: the record is what the retry sweep
    (:func:`retry_mfa_enforcement`), the administrator's screen and the
    admission gate all read, so a policy that did not finish cannot be
    reported as one that did.

    Members are NOT suspended on an auth error (unchanged, spec §C3:
    fail-closed there would lock out a whole org on a hiccup). They are
    instead left unverified, which the admission gate treats as "not
    admitted while the policy is on" — the containment moved from a blanket
    suspension to the door.

    Idempotent: re-running re-asks only what it must and rewrites the same
    record.
    """
    record = mfa_enforcement_for(workspace)
    members = list(
        WorkspaceMember.objects.active()
        .filter(workspace=workspace)
        .select_related("workspace", "user")
        .order_by("invited_at")
    )
    checked = 0
    noncompliant = 0
    unknown = 0
    last_error = ""
    for member in members:
        try:
            status = call(MFA_STATUS, {"user_id": str(member.user_id)}) or {}
        except (
            FunctionNotRegistered,
            FunctionRouteNotConfigured,
            FunctionCallError,
        ) as exc:
            unknown += 1
            last_error = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "auth.mfa_status unavailable (%s) — member %s of workspace %s "
                "stays unverified and is not admitted while require_mfa is on",
                exc,
                member.pk,
                workspace.pk,
            )
            continue
        checked += 1
        compliant = bool(status.get("has_strong_mfa"))
        if not compliant:
            noncompliant += 1
        record_member_mfa(member, compliant=compliant)
    now = timezone.now()
    record.attempts += 1
    record.last_attempt_at = now
    record.checked_members = checked
    record.noncompliant_members = noncompliant
    record.last_error = last_error
    if last_error:
        record.state = MFAEnforcementState.FAILED
        record.completed_at = None
    elif unknown or _members_awaiting_mfa_verification(workspace).exists():
        record.state = MFAEnforcementState.ENFORCING
        record.completed_at = None
    else:
        record.state = MFAEnforcementState.ENFORCED
        record.completed_at = now
    record.save(
        update_fields=[
            "attempts",
            "last_attempt_at",
            "checked_members",
            "noncompliant_members",
            "last_error",
            "state",
            "completed_at",
        ]
    )
    return record


def _members_awaiting_mfa_verification(workspace: Workspace):
    """Active members of *workspace* whose factor nobody has confirmed."""
    return (
        WorkspaceMember.objects.active()
        .filter(workspace=workspace, mfa_compliant__isnull=True)
        .select_related("workspace", "user")
    )


def retry_mfa_enforcement(*, limit: int = 100) -> list:
    """The durable half: re-sweep every workspace that is not ``enforced``.

    Idempotent by construction — it re-reads state from the database and
    re-asks auth, so running it twice costs two calls and changes nothing
    else. A deployment schedules ``manage.py enforce_workspace_mfa``;
    without it the retry still happens lazily, one member at a time, at the
    admission gate.

    Returns the records it touched (newest attempt first is not promised;
    the order is the queue's).
    """
    pending = (
        WorkspaceMFAEnforcement.objects.exclude(state=MFAEnforcementState.ENFORCED)
        .filter(workspace__deleted_at__isnull=True)
        .select_related("workspace")
        .order_by("last_attempt_at")[:limit]
    )
    touched = []
    for record in pending:
        if not security_settings_for(record.workspace).require_mfa:
            # The policy was switched off while this row waited; the lift
            # already ran, so there is nothing left to enforce.
            continue
        touched.append(enforce_require_mfa(record.workspace))
    return touched


def mfa_admission_blocked(member: WorkspaceMember) -> bool:
    """Is this member barred from the workspace by its ``require_mfa`` policy?

    True when the workspace requires a strong second factor and this
    member's compliance is not established. An unverified member is asked
    about on the spot (one ``auth.mfa_status`` call, the answer persisted),
    so the gate heals itself as people arrive; while the answer cannot be
    got, the member stays out.

    This is the "enforce at every admission" half of WORK-01. Without it,
    ``require_mfa`` was enforced exactly once — during a sweep that could
    quietly cover none of the org — and never again for anyone who joined,
    was reinstated, or was missed.
    """
    if member.mfa_compliant:
        return False
    if not security_settings_for(member.workspace).require_mfa:
        return False
    return verify_member_mfa(member) is not True


def _mfa_admission_door():
    """:func:`mfa_admission_blocked` for one batch of members.

    Same verdict per member, with one difference that only ever says no:
    once ``auth.mfa_status`` could not be reached, the rest of the batch is
    not asked — every unverified member is kept out, which is what asking
    would have answered while auth is down. Without it, one batch of 1000
    never-confirmed members during an auth outage was 1000 calls, each
    waiting out its timeout.
    """
    unreachable = False

    def blocked(member: WorkspaceMember) -> bool:
        nonlocal unreachable
        if member.mfa_compliant:
            return False
        if not security_settings_for(member.workspace).require_mfa:
            return False
        if unreachable:
            return True
        answer = verify_member_mfa(member)
        if answer is None:
            unreachable = True
        return answer is not True

    return blocked


def lift_no_mfa_suspensions(workspace: Workspace) -> int:
    """Lift every ``no_mfa`` suspension when require_mfa flips off.

    A policy the org no longer enforces must not keep members locked out
    (their only other exit is enabling MFA). Emits per member; the
    mfa_restored letter is suppressed (its wording is about the USER
    enabling 2FA, not the org dropping the policy).

    One transaction under :func:`lock_workspace`: the bulk member update
    takes member rows in its own order, and outside the workspace lock it
    deadlocks against a membership write holding the lock and a member row
    (PostgreSQL). The caller that switches the policy off runs this inside
    the same transaction, so the policy never commits without it.
    """
    with transaction.atomic():
        lock_workspace(workspace)
        lifted = 0
        members = (
            WorkspaceMember.objects.suspended(reason=SUSPENSION_NO_MFA)
            .filter(workspace=workspace)
            .select_related("workspace", "user")
        )
        for member in members:
            if unsuspend_member(member, notify=False):
                lifted += 1
        # Every stored compliance answer is dropped with the policy. Keeping
        # them would let a workspace that switched MFA off for a year switch
        # it back on and admit people on a year-old "yes" — the enforcement
        # record goes back to pending for the same reason.
        WorkspaceMember.objects.filter(workspace=workspace).update(
            mfa_compliant=None, mfa_verified_at=None
        )
        WorkspaceMFAEnforcement.objects.filter(workspace=workspace).update(
            state=MFAEnforcementState.PENDING,
            completed_at=None,
            checked_members=0,
            noncompliant_members=0,
            last_error="",
        )
    return lifted


def suspend_memberships_without_mfa(user_id) -> int:
    """``user.mfa_disabled`` consumer body: the user lost their last strong
    factor — suspend their memberships in every require_mfa workspace.

    Idempotent (at-least-once delivery): already-suspended memberships are
    filtered out, a redelivery is a no-op.
    """
    suspended = 0
    members = (
        WorkspaceMember.objects.active()
        .filter(user_id=user_id)
        .select_related("workspace", "user")
    )
    for member in members:
        workspace = member.workspace
        if workspace.deleted_at:
            continue
        if security_settings_for(workspace).require_mfa:
            # The event IS the answer auth would give — record it as such,
            # so the admission gate does not spend a call re-asking.
            record_member_mfa(member, compliant=False)
            suspended += 1
    return suspended


def lift_no_mfa_suspensions_for_user(user_id) -> int:
    """``user.mfa_enabled`` consumer body: the user gained a strong factor —
    lift their ``no_mfa`` suspensions (ONLY that reason; suspensions for
    other/future reasons are none of MFA's business). Idempotent.
    """
    lifted = 0
    members = (
        WorkspaceMember.objects.suspended(reason=SUSPENSION_NO_MFA)
        .filter(user_id=user_id)
        .select_related("workspace", "user")
    )
    for member in members:
        if unsuspend_member(member):
            lifted += 1
        # Same reasoning as the disable consumer: auth just told us the
        # factor exists, so the membership is verified without a call.
        member.mfa_compliant = True
        member.mfa_verified_at = timezone.now()
        member.save(update_fields=["mfa_compliant", "mfa_verified_at"])
    return lifted


def suspend_memberships_for_deactivated_user(user_id) -> int:
    """``user.deactivated`` consumer body (#92): the ACCOUNT was
    administratively deactivated in auth — suspend every membership it holds.

    Unlike the MFA consumer this is not policy-conditional: no workspace
    setting can make a deactivated account admissible, so every accepted
    membership goes, whatever the workspace's security settings say. The
    same suspension mechanism as everywhere else (``suspended_at`` +
    reason), NOT a second way to switch a membership off — the row, the
    role and the history stay, and :func:`lift_deactivation_suspensions_for_user`
    puts them back verbatim.

    Emphatically not deletion: the GDPR erasure path
    (``user.deleted`` → :meth:`WorkspacesGDPRProvider.delete`) removes rows
    and is a different event with different, irreversible consequences.

    Idempotent (at-least-once delivery): a member already suspended for any
    reason is filtered out, so a redelivery neither fails nor overwrites the
    original ``suspended_at``/``suspension_reason``. That also means a
    membership already suspended for ``no_mfa`` keeps that reason — and
    stays suspended after reactivation, which is correct: the MFA gap did
    not go away because the account came back.

    Soft-deleted workspaces are skipped, as in the MFA consumer: there is no
    access left to revoke there, and touching them would emit noise.

    Returns the number of memberships suspended by this call.
    """
    suspended = 0
    members = (
        WorkspaceMember.objects.active()
        .filter(user_id=user_id)
        .select_related("workspace", "user")
    )
    for member in members:
        if member.workspace.deleted_at:
            continue
        # notify=False: the account has just lost every way in — a per
        # workspace letter to an address the owner can no longer act on is
        # noise, and suspend_member only writes the MFA-worded one anyway.
        if suspend_member(
            member, reason=SUSPENSION_ACCOUNT_DEACTIVATED, notify=False
        ):
            suspended += 1
    return suspended


def lift_deactivation_suspensions_for_user(user_id) -> int:
    """``user.reactivated`` consumer body (#92): the account is admitted
    again — lift the suspensions THIS module put on for it.

    Only ``account_deactivated`` ones. A ``no_mfa`` suspension is the MFA
    consumer's to lift and stays put, or restoring an account would silently
    walk an MFA-less user back into a require_mfa workspace.

    Without this the deactivation half is a trap: the user logs back in
    (the session guard admits them again) and sees an empty product.
    Idempotent — an already-active membership is filtered out.
    """
    lifted = 0
    members = (
        WorkspaceMember.objects.suspended(reason=SUSPENSION_ACCOUNT_DEACTIVATED)
        .filter(user_id=user_id)
        .select_related("workspace", "user")
    )
    for member in members:
        if unsuspend_member(member, notify=False):
            lifted += 1
    return lifted


def set_preferred_workspace(*, user, workspace_id) -> WorkspaceMember | None:
    """Record the person's EXPLICIT choice of home workspace, or clear it.

    ``workspace_id=None`` clears; otherwise the target must be a workspace
    the caller ACTIVELY belongs to (``MembershipQuerySet.active`` — an
    invitation not yet accepted and a suspended membership are both "cannot
    open it", and pointing a client at a workspace it cannot open is the
    defect this whole axis exists to remove). Returns the newly preferred
    membership, or ``None`` when the choice was cleared.

    Raises :class:`WorkspaceMember.DoesNotExist` when the target is not an
    active membership of this user — deleted, never existed, and belongs to
    somebody else are deliberately indistinguishable to the caller.

    Clear-then-set inside one transaction, because the invariant is a
    partial unique constraint ("at most one preferred row per user") and two
    devices switching at the same moment would otherwise raise IntegrityError
    at whichever landed second.
    """
    with transaction.atomic():
        current = WorkspaceMember.objects.select_for_update().filter(
            user=user, is_preferred=True
        )
        if workspace_id is None:
            current.update(is_preferred=False)
            return None
        target = (
            WorkspaceMember.objects.active()
            .filter(user=user, workspace_id=workspace_id, workspace__deleted_at__isnull=True)
            .select_related("workspace")
            .first()
        )
        if target is None:
            raise WorkspaceMember.DoesNotExist(workspace_id)
        current.exclude(pk=target.pk).update(is_preferred=False)
        if not target.is_preferred:
            target.is_preferred = True
            target.save(update_fields=["is_preferred"])
        return target


def preferred_workspace_id_for(user) -> str:
    """The caller's stated home workspace as a string id, or "".

    Filtered through :meth:`MembershipQuerySet.active` and the workspace's
    own soft-delete, so a preference set before a suspension simply goes
    quiet while the suspension lasts and returns when it lifts — the flag
    itself is never touched by the lifecycle.
    """
    member = (
        WorkspaceMember.objects.active()
        .filter(user=user, is_preferred=True, workspace__deleted_at__isnull=True)
        .only("workspace_id")
        .first()
    )
    return str(member.workspace_id) if member else ""


def instance_owner_ids() -> set:
    """User ids of the instance's owners — the OWNERs of its default workspace.

    There is no separate "instance owner" role in this module, and inventing
    one would be a second authority to keep in sync with the first. The
    instance's default workspace (``DEFAULT_WORKSPACE_ID``) is already the
    deployment's declared centre; whoever owns it owns the deployment.

    Empty when no default workspace is configured, when it has been deleted,
    or when nobody actively owns it. Empty is a real answer, not a fallback:
    under the ``instance_owner`` creation policy it means nobody may create a
    workspace through the API, which is the safe reading of "the instance
    never said who is in charge" — and is what W002 warns about at boot.
    """
    configured = str(workspaces_settings.DEFAULT_WORKSPACE_ID or "").strip()
    if not configured:
        return set()
    try:
        uuid.UUID(configured)
    except (TypeError, ValueError):
        return set()
    return set(
        WorkspaceMember.objects.active()
        .filter(
            workspace_id=configured,
            role=Role.OWNER,
            workspace__deleted_at__isnull=True,
        )
        .values_list("user_id", flat=True)
    )


def can_create_workspace(user) -> bool:
    """May *user* create a workspace on this instance (``WORKSPACE_CREATE_POLICY``)?

    The one place the policy is evaluated, so the gate on ``POST /workspaces``
    and the ``can_create_workspace`` flag a client draws its "+ New space"
    control from can never disagree — a button that 403s and a missing button
    that should be there are the same defect from two sides.

    An anonymous account is refused under every policy: a workspace has an
    owner, and a throwaway session cannot be one (the same reason
    ``WorkspaceListCreateView.post`` states at its own guard).
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_anonymous", False):
        return False
    policy = workspace_create_policy()
    if policy == CREATE_POLICY_OPEN:
        return True
    if policy == CREATE_POLICY_CLOSED:
        return False
    return user.pk in instance_owner_ids()


# ---------------------------------------------------------------------------
# Membership entry (0.41): who an invitation is addressed to, join codes,
# join requests and the caller's access state per workspace.
# ---------------------------------------------------------------------------


def _verified_email_of(user) -> str:
    """The account's email, lower-cased, if the account VERIFIED it, else ""."""
    if not getattr(user, "is_email_verified", False):
        return ""
    return (getattr(user, "email", "") or "").strip().lower()


def invitation_addressed_to(
    invitation: WorkspaceInvitation, user, *, by_token: bool = False
) -> bool:
    """Whether *user* is the person *invitation* names.

    Phone anchor: the account's VERIFIED phone in E.164 — an unverified
    number on an account proves nothing. Email anchor, *by_token*: the
    account's address, case-insensitively (the rule the token accept always
    had — the link reached that mailbox). Email anchor without the token
    (accept by id): the account's VERIFIED email, since an address typed
    into an account is no proof of the mailbox.
    """
    from .phones import verified_phone_of

    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if invitation.phone:
        from .conf import phone_invitations_on

        # Without the token a phone anchor names nobody while phone
        # invitations are off; the link itself stays the proof.
        if not by_token and not phone_invitations_on():
            return False
        return verified_phone_of(user) == invitation.phone
    if by_token:
        email = (getattr(user, "email", "") or "").strip().lower()
    else:
        email = _verified_email_of(user)
    return bool(email) and email == invitation.email.lower()


def invitations_addressed_to(user, *, email: bool = True, phone: bool | None = None):
    """Live invitations naming *user* by verified email or verified phone.

    No token is involved here, so only an address the account proved
    counts (see :func:`invitation_addressed_to`). *email* / *phone* choose
    the anchors looked at; *phone* defaults to whether phone invitations
    are on (``WORKSPACES_PHONE_INVITATIONS``).
    """
    from .conf import phone_invitations_on
    from .phones import verified_phone_of

    if phone is None:
        phone = phone_invitations_on()
    anchors = models.Q(pk__in=[])
    address = _verified_email_of(user) if email else ""
    if address:
        anchors |= models.Q(email__iexact=address)
    number = verified_phone_of(user) if phone else None
    if number:
        anchors |= models.Q(phone=number)
    return (
        WorkspaceInvitation.objects.pending()
        .filter(anchors, workspace__deleted_at__isnull=True)
        .select_related("workspace")
    )


#: Join-code alphabet: upper-case letters and digits minus the look-alikes
#: 0/O, 1/I/L — a code is read aloud and typed by hand.
JOIN_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def _normalize_join_code(raw) -> str:
    """Upper-case, without spaces and dashes: what a person typed → the key."""
    if not isinstance(raw, str):
        return ""
    return "".join(ch for ch in raw.upper() if ch not in " -\t")


def workspace_by_join_code(raw) -> Workspace | None:
    """The live workspace *raw* is the join code of, or None.

    None for every code while ``WORKSPACES_JOIN_CODES`` is off: a code
    stored earlier admits nobody (it is kept, and works again once the axis
    is back on). Every consumer of a code reads it through here.
    """
    from .conf import join_codes_on

    if not join_codes_on():
        return None
    code = _normalize_join_code(raw)
    if not code:
        return None
    return Workspace.objects.filter(join_code=code, deleted_at__isnull=True).first()


def _mint_join_code() -> str:
    import secrets

    from .conf import join_code_length

    return "".join(
        secrets.choice(JOIN_CODE_ALPHABET) for _ in range(join_code_length())
    )


@transaction.atomic
def rotate_join_code(
    *, workspace: Workspace, actor, reverify_actor: bool = False
) -> str:
    """Mint a new join code for *workspace* (turning joining by code on).

    The old code stops working the moment this commits. Collisions are
    retried inside a savepoint against the unique index, never pre-checked
    with a read another transaction can invalidate. ``reverify_actor=True``
    (the library's door) re-checks ``members.join_code.manage`` under the
    lock (:class:`ActorMandateLost`).
    """
    from django.db import IntegrityError

    locked = lock_workspace(workspace)
    if locked is None:
        raise Workspace.DoesNotExist("workspace is gone")
    if reverify_actor:
        _reverify_actor(locked.pk, actor, "members.join_code.manage")
    for _ in range(8):
        code = _mint_join_code()
        try:
            with transaction.atomic():
                Workspace.objects.filter(pk=locked.pk).update(
                    join_code=code, updated_at=timezone.now()
                )
        except IntegrityError:
            continue
        break
    else:  # pragma: no cover - 8 collisions in a ~1e12 space
        raise RuntimeError("could not mint a unique join code")
    record_audit(workspace=locked, action=AuditAction.JOIN_CODE_ROTATED, actor=actor)
    return code


@transaction.atomic
def disable_join_code(
    *, workspace: Workspace, actor, reverify_actor: bool = False
) -> None:
    """Turn joining by code off. Pending requests stay decidable.

    ``reverify_actor=True`` as in :func:`rotate_join_code`.
    """
    locked = lock_workspace(workspace)
    if locked is None:
        raise Workspace.DoesNotExist("workspace is gone")
    if reverify_actor:
        _reverify_actor(locked.pk, actor, "members.join_code.manage")
    if locked.join_code is None:
        return
    Workspace.objects.filter(pk=locked.pk).update(
        join_code=None, updated_at=timezone.now()
    )
    record_audit(
        workspace=locked,
        action=AuditAction.JOIN_CODE_ROTATED,
        actor=actor,
        disabled=True,
    )


class AlreadyMember(Exception):
    """The requester already holds a membership in the workspace."""


class JoinRequestPending(Exception):
    """A different pending request of this user exists for the workspace."""

    def __init__(self, join_request: JoinRequest):
        self.join_request = join_request
        super().__init__(str(join_request.pk))


class JoinRequestNotPending(Exception):
    """The request was decided or withdrawn before this transition."""


def _join_request_event(join_request: JoinRequest, **extra) -> dict:
    return {
        "workspace_id": str(join_request.workspace_id),
        "join_request_id": str(join_request.pk),
        "user_id": str(join_request.user_id),
        **extra,
    }


@transaction.atomic
def submit_join_request(*, workspace: Workspace, user, payload) -> tuple[JoinRequest, bool]:
    """File a join request; returns ``(request, created)``.

    The host validator runs first (``JOIN_REQUEST_VALIDATOR``) and its
    answer is what is stored. A pending request of the same user for the
    same workspace with the SAME payload is returned as is (``created`` is
    False) — a retried submit is not a second request; with a different
    payload it raises :class:`JoinRequestPending`. The database holds the
    "one pending per (workspace, user)" rule; two simultaneous submits meet
    at that index and the loser is answered from the winner's row.

    Raises :class:`AlreadyMember` for an account that holds an accepted
    membership (suspended included — re-applying is not how a suspension
    ends), and :class:`~stapel_workspaces.hooks.HookRefused` from the host.
    """
    from django.db import IntegrityError

    from .hooks import check_payload, run_join_request_validator

    payload = check_payload(payload)
    if WorkspaceMember.objects.filter(workspace=workspace, user=user).accepted().exists():
        raise AlreadyMember()
    payload = run_join_request_validator(workspace=workspace, user=user, payload=payload)

    def _answer_from(existing: JoinRequest) -> tuple[JoinRequest, bool]:
        if existing.payload == payload:
            return existing, False
        raise JoinRequestPending(existing)

    existing = (
        JoinRequest.objects.select_for_update()
        .pending()
        .filter(workspace=workspace, user=user)
        .first()
    )
    if existing is not None:
        return _answer_from(existing)
    try:
        with transaction.atomic():
            join_request = JoinRequest.objects.create(
                workspace=workspace, user=user, payload=payload
            )
    except IntegrityError:
        existing = JoinRequest.objects.pending().filter(
            workspace=workspace, user=user
        ).first()
        if existing is None:
            raise
        return _answer_from(existing)
    record_audit(
        workspace=workspace,
        action=AuditAction.JOIN_REQUEST_SUBMITTED,
        actor=user,
        subject=user,
    )
    emit(EVENT_WORKSPACE_JOIN_REQUEST_SUBMITTED, _join_request_event(join_request))
    return join_request, True


def _lock_pending_request(join_request: JoinRequest) -> JoinRequest:
    """Re-read *join_request* as pending under its row lock.

    The workspace row is locked FIRST, the same order approve takes (it
    counts seats under the workspace lock): a cancel or decline that locked
    the request first and the workspace later (writes referencing the
    workspace take a key-share lock on it) deadlocks against a concurrent
    approval on PostgreSQL.
    """
    lock_workspace(join_request.workspace_id)
    locked = (
        JoinRequest.objects.select_for_update()
        .pending()
        .select_related("workspace", "user")
        .filter(pk=join_request.pk)
        .first()
    )
    if locked is None:
        raise JoinRequestNotPending()
    return locked


@transaction.atomic
def approve_join_request(
    *, join_request: JoinRequest, actor, role: str, reverify_actor: bool = False
) -> tuple[JoinRequest, WorkspaceMember]:
    """Approve: the membership, the host's rows and the decision — one commit.

    Under the workspace lock (seats are counted there, as on accept) the
    request is re-read as pending, the membership is created with *role*
    (or an existing one is kept as it is), the org's first-login policies
    are applied, and ``JOIN_REQUEST_APPROVE_HOOK`` runs. Any of them
    failing rolls everything back: no "approved" without the member, no
    member without the host's half.

    Raises :class:`JoinRequestNotPending` (a concurrent decision got there
    first — approving twice creates nothing twice), ``EntitlementDenied``,
    ``ValueError`` when the workspace is gone, and whatever the hook raises.
    With ``reverify_actor=True`` (the library's door) also
    :class:`ActorMandateLost` when *actor* no longer holds
    ``members.requests.decide`` (or the rank for *role*) under the lock.
    """
    from .hooks import run_join_request_approve_hook

    workspace = lock_workspace(join_request.workspace_id)
    if workspace is None:
        raise ValueError("workspace is gone")
    if reverify_actor:
        _reverify_rank(
            _reverify_actor(workspace.pk, actor, "members.requests.decide"), role
        )
    locked = _lock_pending_request(join_request)
    user = locked.user
    now = timezone.now()
    member = (
        WorkspaceMember.objects.select_for_update()
        .filter(workspace=workspace, user=user)
        .first()
    )
    created = member is None or member.accepted_at is None
    if created:
        verdict = check_org_entitlement(
            workspace,
            ENT_MEMBERS_MAX,
            quantity=member_seats_quantity(workspace, additional=1),
        )
        if not verdict.allowed:
            raise EntitlementDenied(ENT_MEMBERS_MAX, verdict)
        if member is None:
            member = WorkspaceMember.objects.create(
                workspace=workspace,
                user=user,
                role=role,
                invited_by=actor,
                accepted_at=now,
            )
        else:
            member.role = role
            member.accepted_at = now
            member.save(update_fields=["role", "accepted_at"])
        apply_first_login_policies(
            user_id=user.pk,
            policies=security_settings_for(workspace).policies_for_invited_members(),
        )
    locked.status = JoinRequestStatus.APPROVED
    locked.role = member.role
    locked.decided_by = actor
    locked.decided_at = now
    locked.save(update_fields=["status", "role", "decided_by", "decided_at", "updated_at"])
    run_join_request_approve_hook(
        join_request=locked, member=member, actor=actor, created=created
    )
    record_audit(
        workspace=workspace,
        action=AuditAction.JOIN_REQUEST_APPROVED,
        actor=actor,
        subject=user,
        role=member.role,
    )
    emit(
        EVENT_WORKSPACE_JOIN_REQUEST_APPROVED,
        _join_request_event(
            locked, role=str(member.role), decided_by=str(actor.pk), member_created=created
        ),
    )
    if created:
        record_audit(
            workspace=workspace,
            action=AuditAction.MEMBER_JOINED,
            actor=actor,
            subject=user,
            role=member.role,
            join_request=str(locked.pk),
        )
        emit(
            "workspace.member_joined",
            {
                "workspace_id": str(workspace.pk),
                "user_id": str(user.pk),
                "role": str(member.role),
            },
        )
        invalidate_membership_cache(workspace.pk, user.pk, absence_is_normal=True)
        workspace_member_changed.send(
            sender=WorkspaceMember,
            workspace=workspace,
            user=user,
            role=member.role,
            action="added",
        )
    return locked, member


@transaction.atomic
def decline_join_request(
    *, join_request: JoinRequest, actor, reason: str = "", reverify_actor: bool = False
) -> JoinRequest:
    """An admin says no. The reason is shown to the requester.

    Raises :class:`JoinRequestNotPending`. With ``reverify_actor=True``
    (the library's door) also :class:`ActorMandateLost` when *actor* lost
    ``members.requests.decide`` before the lock — including when the
    workspace was soft-deleted meanwhile; without it a request in a
    soft-deleted workspace stays declinable, as before.
    """
    if reverify_actor:
        lock_workspace(join_request.workspace_id)
        _reverify_actor(join_request.workspace_id, actor, "members.requests.decide")
    locked = _lock_pending_request(join_request)
    locked.status = JoinRequestStatus.DECLINED
    locked.decided_by = actor
    locked.decided_at = timezone.now()
    locked.reason = (reason or "").strip()[:500]
    locked.save(update_fields=["status", "decided_by", "decided_at", "reason", "updated_at"])
    record_audit(
        workspace=locked.workspace_id,
        action=AuditAction.JOIN_REQUEST_DECLINED,
        actor=actor,
        subject=locked.user_id,
    )
    emit(
        EVENT_WORKSPACE_JOIN_REQUEST_DECLINED,
        _join_request_event(locked, decided_by=str(actor.pk)),
    )
    return locked


@transaction.atomic
def cancel_join_request(*, join_request: JoinRequest, user) -> JoinRequest:
    """The requester withdraws their own pending request."""
    locked = _lock_pending_request(join_request)
    if str(locked.user_id) != str(user.pk):
        raise JoinRequestNotPending()
    locked.status = JoinRequestStatus.CANCELLED
    locked.decided_at = timezone.now()
    locked.save(update_fields=["status", "decided_at", "updated_at"])
    record_audit(
        workspace=locked.workspace_id,
        action=AuditAction.JOIN_REQUEST_CANCELLED,
        actor=user,
        subject=user,
    )
    emit(EVENT_WORKSPACE_JOIN_REQUEST_CANCELLED, _join_request_event(locked))
    return locked


#: Access states, strongest first (see :func:`access_states`).
ACCESS_MEMBER = "member"
ACCESS_SUSPENDED = "suspended"
ACCESS_INVITED = "invited"
ACCESS_PENDING = "pending"
ACCESS_REVOKED = "revoked"
ACCESS_GUEST = "guest"
_ACCESS_ORDER = (
    ACCESS_MEMBER,
    ACCESS_SUSPENDED,
    ACCESS_INVITED,
    ACCESS_PENDING,
    ACCESS_REVOKED,
)


def access_states(user, workspace_id=None) -> list[dict]:
    """The caller's standing in every workspace they have one in.

    One entry per workspace, the strongest state winning:
    ``member`` (active membership) > ``suspended`` (accepted, suspended) >
    ``invited`` (a live invitation names them) > ``pending`` (their join
    request awaits a decision) > ``revoked`` (an admin removed them).
    A workspace with none of these is absent — the caller is a ``guest``
    there. With *workspace_id* the list holds at most that workspace.

    Each entry: ``workspace_id``, ``workspace_name``, ``state``,
    ``invitation_id`` / ``join_request_id`` when that is what the state
    rests on, ``since`` (when that state began).

    Only the features that are on are reported: ``invited`` by email needs
    ``WORKSPACES_MY_INVITATIONS``, by phone ``WORKSPACES_PHONE_INVITATIONS``;
    ``pending`` needs ``WORKSPACES_JOIN_CODES``.
    """
    from .conf import join_codes_on, my_invitations_on, phone_invitations_on

    found: dict[str, dict] = {}

    def offer(ws, state, since, **ids):
        key = str(ws.pk)
        current = found.get(key)
        if current is not None and _ACCESS_ORDER.index(current["state"]) <= _ACCESS_ORDER.index(state):
            return
        found[key] = {
            "workspace_id": ws.pk,
            "workspace_name": ws.name,
            "state": state,
            "since": since,
            "invitation_id": ids.get("invitation_id"),
            "join_request_id": ids.get("join_request_id"),
        }

    def scoped(qs, field="workspace_id"):
        qs = qs.filter(workspace__deleted_at__isnull=True)
        return qs.filter(**{field: workspace_id}) if workspace_id else qs

    for m in scoped(WorkspaceMember.objects.filter(user=user).accepted()).select_related("workspace"):
        if m.suspended_at is not None:
            offer(m.workspace, ACCESS_SUSPENDED, m.suspended_at)
        else:
            offer(m.workspace, ACCESS_MEMBER, m.accepted_at)
    invited = invitations_addressed_to(
        user, email=my_invitations_on(), phone=phone_invitations_on()
    )
    for inv in scoped(invited):
        offer(inv.workspace, ACCESS_INVITED, inv.created_at, invitation_id=inv.pk)
    if join_codes_on():
        for jr in scoped(JoinRequest.objects.filter(user=user).pending()).select_related("workspace"):
            offer(jr.workspace, ACCESS_PENDING, jr.created_at, join_request_id=jr.pk)
    for rm in scoped(WorkspaceMemberRemoval.objects.filter(user=user)).select_related("workspace"):
        offer(rm.workspace, ACCESS_REVOKED, rm.removed_at)
    return sorted(found.values(), key=lambda e: (e["workspace_name"], str(e["workspace_id"])))


def surface_capabilities():
    """What ``GET v1/capabilities`` answers: the surfaces this deployment serves.

    Each boolean reads the same flag tuple the URLconf gates its block with
    (``urls_v1.*_FLAGS``). The URLconf fixes the routes when it is imported;
    this answer is computed from the settings on every request. They agree
    while the settings do not change after import and the host mounts the
    shipped factories without ``enabled=True``; a forced block is served
    while this answer, the service gates and core's ``W001`` say off.
    """
    from stapel_core.django.surface import flags_on

    from . import urls_v1 as gates
    from .conf import workspace_create_policy
    from .dto import InvitationSurfaceCapabilities, WorkspacesCapabilitiesResponse

    s = workspaces_settings
    email = flags_on(s, gates.INVITATIONS_FLAGS)
    return WorkspacesCapabilitiesResponse(
        invitations=InvitationSurfaceCapabilities(
            email=email,
            # A field of the invite route: there only while that route is.
            phone=email and flags_on(s, gates.PHONE_INVITATIONS_FLAGS),
            mine=flags_on(s, gates.MY_INVITATIONS_FLAGS),
        ),
        join_codes=flags_on(s, gates.JOIN_CODES_FLAGS),
        access_state=flags_on(s, gates.ACCESS_STATE_FLAGS),
        provisioning=flags_on(s, gates.PROVISIONING_FLAGS),
        internal_api=flags_on(s, gates.INTERNAL_API_FLAGS),
        create_policy=workspace_create_policy(),
    )
