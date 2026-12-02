"""Permission helpers for workspaces.

Two layers (org-program spec §A2):

* **Roles** — ``role_at_least`` orders roles by the ``rank`` of the effective
  registry (``capabilities.effective_roles``). The builtin four keep their
  historical order (viewer < member < admin < owner) — the
  backward-compatibility gate of the 0.6 mandate model.
* **Capabilities** — ``has_capability`` / ``require_capability`` answer
  "may this user do <domain>.<action> in this workspace" against the same
  registry (wildcards included). "Active membership" means accepted AND
  not suspended (org-program spec §C3): suspension is not removal — the
  row stays, but it stops counting for every access check until lifted.
  Callers that must SEE a suspended row (the view layer, to answer
  ``error.403.membership_suspended`` instead of a bare not-a-member 403)
  pass ``include_suspended=True`` explicitly.
"""

from .capabilities import role_has_capability, role_rank
from .models import Role, WorkspaceMember

# Historical hierarchy of the builtin four (higher index = more powerful).
# Kept as a public name for backward compatibility; ordering now derives
# from the registry ranks (100/200/300/400) — same order by construction.
ROLE_HIERARCHY = [Role.VIEWER, Role.MEMBER, Role.ADMIN, Role.OWNER]


def role_at_least(role: str, minimum: str) -> bool:
    """True if *role* ranks at least *minimum* in the effective registry.

    Unknown roles (either side) → False, matching the pre-rank behavior for
    values outside the hierarchy. Custom registry roles participate via
    their ``rank``.
    """
    rank = role_rank(role)
    minimum_rank = role_rank(minimum)
    if rank is None or minimum_rank is None:
        return False
    return rank >= minimum_rank


def get_membership(
    workspace_id, user_id, *, include_suspended: bool = False
) -> WorkspaceMember | None:
    """Active membership of the user in the workspace.

    Active = accepted AND not suspended (spec §C3), in a workspace that is
    not soft-deleted. ``include_suspended``
    widens the lookup to suspended rows — for surfaces that must
    distinguish "suspended member" from "not a member" (the view layer's
    ``membership_suspended`` 403); authorization decisions never pass it.

    **The MFA door (WORK-01).** In a workspace whose ``require_mfa`` policy
    is on, a membership whose second factor has never been confirmed is not
    an admission: the member is asked about here, once, and the answer is
    stored. Before this, the policy was applied by a single sweep at the
    moment it was switched on — anyone who joined afterwards, or whom the
    sweep never reached because auth was down, walked in unchecked while
    the organization was told MFA was required.

    A workspace without the policy pays nothing for this: the settings
    block rides on the row already joined here.
    """
    # A soft-deleted workspace admits nobody: the comm provider and the
    # internal endpoint ask here without a door of their own.
    qs = WorkspaceMember.objects.filter(
        workspace_id=workspace_id,
        user_id=user_id,
        workspace__deleted_at__isnull=True,
    ).select_related("workspace")
    qs = qs.accepted() if include_suspended else qs.active()
    membership = qs.first()
    if membership is None:
        return None
    from .services import mfa_admission_blocked

    if mfa_admission_blocked(membership):
        return None
    return membership


def _user_keys(user_ids) -> dict:
    """``{canonical str(pk): [every spelling the caller used]}`` for the valid ids.

    The canonical form is what ``str(member.user_id)`` gives back, whatever
    the user model's primary key is; an id the key field cannot hold is
    nobody, as it is for :func:`get_membership`. One user named twice
    (``"ab…"`` and ``"AB…"``, a str and a UUID) keeps both spellings, so
    each gets the answer the single path gives it.
    """
    from django.core.exceptions import ValidationError

    field = WorkspaceMember._meta.get_field("user").target_field
    keys: dict = {}
    for raw in user_ids or ():
        if raw is None or raw == "":
            continue
        try:
            value = field.to_python(raw)
        except (ValidationError, ValueError, TypeError, AttributeError):
            continue
        if value is None:
            continue
        spellings = keys.setdefault(str(value), [])
        if raw not in spellings:
            spellings.append(raw)
    return keys


def _admitted_members(workspace_id, user_ids, *, roles=None) -> dict:
    """The batch form of :func:`get_membership`: ``{canonical user id: member}``.

    The same rule, row for row: accepted and not suspended, in a workspace
    that is not soft-deleted, through the MFA door. One query for the rows;
    the door asks ``auth.mfa_status`` (and stores the answer) only for a
    member whose second factor a ``require_mfa`` workspace has not seen
    confirmed — exactly the members the single-user path would ask about.

    *roles* (an iterable of role names) narrows the rows before the door, so
    a capability question never asks auth about a member who could not hold
    the capability anyway; the answer for the rows kept is unchanged.
    """
    from django.core.exceptions import ValidationError

    keys = _user_keys(user_ids)
    if not keys or not workspace_id:
        return {}
    try:
        qs = WorkspaceMember.objects.filter(
            workspace_id=workspace_id,
            user_id__in=list(keys),
            workspace__deleted_at__isnull=True,
        ).active().select_related("workspace")
        if roles is not None:
            qs = qs.filter(role__in=list(roles))
        rows = list(qs)
    except (ValidationError, ValueError, TypeError):
        # A workspace id the column cannot hold names no workspace.
        return {}
    from .services import _mfa_admission_door

    blocked = _mfa_admission_door()
    return {str(m.user_id): m for m in rows if not blocked(m)}


def _roles_holding(capability: str) -> list[str]:
    """Every role of the effective registry that grants *capability*.

    Read from the registry (builtin roles + the host's ``ROLES`` overlay),
    so a host role behaves here exactly as in :func:`role_has_capability`.
    A row whose role is not in the registry holds nothing, as there.
    """
    from .capabilities import effective_roles

    if not capability:
        return []
    return [r for r in effective_roles() if role_has_capability(r, capability)]


def members_of(workspace_id, user_ids) -> set:
    """The subset of *user_ids* :func:`get_membership` admits to *workspace_id*.

    Returned as the ids were given (strings in, the same strings out; every
    spelling of an admitted user). One query however many ids — the
    fan-out form of "is this user a member".
    """
    keys = _user_keys(user_ids)
    return {raw for k in _admitted_members(workspace_id, keys) for raw in keys[k]}


def holders_of(workspace_id, capability: str, user_ids) -> set:
    """The subset of *user_ids* :func:`has_capability` answers True for.

    Same registry, wildcards and host role overlays as the single-user
    check; one query however many ids.
    """
    roles = _roles_holding(capability)
    if not roles:
        return set()
    keys = _user_keys(user_ids)
    return {
        raw
        for k in _admitted_members(workspace_id, keys, roles=roles)
        for raw in keys[k]
    }


def members_holding(workspace_id, capability: str, limit: int) -> list[str]:
    """Up to *limit* ids of the workspace's members holding *capability*.

    Every id passes :func:`has_capability`. Ordered by when the membership
    was created (oldest first, then id), so a picker shows a stable list.
    One query when the MFA door turns nobody away; each further window is
    another query, never one per member. Windows continue after the last
    row seen (keyset), not at an offset: the door suspends a member auth
    says has no second factor, which would shift an offset past a holder.
    """
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        return []
    roles = _roles_holding(capability)
    if limit <= 0 or not roles or not workspace_id:
        return []
    from django.core.exceptions import ValidationError
    from django.db.models import Q

    from .services import _mfa_admission_door

    blocked = _mfa_admission_door()
    found: list[str] = []
    after = None
    while len(found) < limit:
        try:
            qs = (
                WorkspaceMember.objects.filter(
                    workspace_id=workspace_id,
                    role__in=roles,
                    workspace__deleted_at__isnull=True,
                )
                .active()
                .select_related("workspace")
                .order_by("invited_at", "pk")
            )
            if after is not None:
                qs = qs.filter(
                    Q(invited_at__gt=after.invited_at)
                    | Q(invited_at=after.invited_at, pk__gt=after.pk)
                )
            window = list(qs[:limit])
        except (ValidationError, ValueError, TypeError):
            return []
        if not window:
            break
        after = window[-1]
        for member in window:
            if not blocked(member):
                found.append(str(member.user_id))
                if len(found) == limit:
                    break
        if len(window) < limit:
            break
    return found


def require_role(workspace_id, user_id, minimum: str) -> WorkspaceMember | None:
    """Return membership if user has at least `minimum` role, else None."""
    membership = get_membership(workspace_id, user_id)
    if membership and role_at_least(membership.role, minimum):
        return membership
    return None


def has_capability(workspace_id, user_id, capability: str) -> bool:
    """True if the user's active membership grants *capability*."""
    return require_capability(workspace_id, user_id, capability) is not None


def require_capability(workspace_id, user_id, capability: str) -> WorkspaceMember | None:
    """Return membership if the user holds *capability*, else None.

    Only accepted, non-suspended memberships count (spec §C3). Deny-by-
    default: no membership, a suspended membership, an unknown role, or a
    role without the capability all return None.
    """
    membership = get_membership(workspace_id, user_id)
    if membership and role_has_capability(membership.role, capability):
        return membership
    return None


def has_active_mandate(user) -> bool:
    """True if *user* holds at least one active mandate ANYWHERE.

    Active = accepted AND not suspended (:meth:`MembershipQuerySet.active`),
    in a workspace that has not been soft-deleted — the same filter
    ``WorkspaceListCreateView.get`` applies to a member's own workspace
    list, so this predicate and that endpoint always agree.

    Deliberately workspace-agnostic — it does not take a ``workspace_id``.
    A caller asking "may X act in WORKSPACE W" wants
    :func:`get_membership`/:func:`has_capability` instead; this one answers
    "does X hold a mandate ANYWHERE at all", which is a different question
    (a member of workspace A is still mandate-less in workspace B).
    """
    if getattr(user, "is_anonymous", False):
        return False
    return has_active_mandate_for_id(getattr(user, "pk", None))


def has_active_mandate_for_id(user_id) -> bool:
    """:func:`has_active_mandate` addressed by id — the wire form.

    The comm provider (``workspaces.check_mandate``) is handed a user id, not
    a user object, and a second copy of this filter is how two callers start
    disagreeing about what "active" means. One predicate, two front doors.
    """
    if not user_id:
        return False
    return (
        WorkspaceMember.objects.active()
        .filter(user_id=user_id, workspace__deleted_at__isnull=True)
        .exists()
    )


def is_guest(user) -> bool:
    """True if *user* is a guest: authenticated with NO active mandate anywhere.

    THE canonical guest predicate (mandate-model vardict, 2026-08-03,
    developer's decision #1: guest is a STATE, "authenticated but without an
    active mandate", not a role). An anonymous session is guest by
    construction (:func:`has_active_mandate` is unconditionally False for
    it — it can hold no ``WorkspaceMember`` row at all); a REGISTERED
    account with zero accepted, non-suspended memberships gets the exact
    same answer, on purpose — the owner's decision was that both get "the
    same incomplete dashboard as Anonymous".

    Modeling this as a role was rejected during the vardict: a role needs a
    ``WorkspaceMember`` row to live on, and minting one for every guest
    would make guests count against seat billing, MFA suspension sweeps,
    member listings and GDPR erasure — machinery built for people who
    actually joined something. It also cannot express "member of org A,
    guest of org B's resource", because a role is absolute and guestness is
    relational (user × workspace). This predicate has neither problem: it
    reads existing rows and creates none.
    """
    return not has_active_mandate(user)
