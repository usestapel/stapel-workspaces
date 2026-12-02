"""comm Function providers of the workspaces module.

Other modules check membership by name — no import of this app, no HTTP
client code (the transport is deployment configuration, see STAPEL_COMM):

    from stapel_core.comm import call

    result = call(
        "workspaces.check_membership",
        {"workspace_id": str(workspace_id), "user_id": str(user_id)},
    )
    # -> {"is_member": bool, "role": str | None, "capabilities": [str],
    #     "connectors_allowed": bool}

    result = call(
        "workspaces.check_capability",
        {"workspace_id": ..., "user_id": ..., "capability": "meetings.kick"},
    )
    # -> {"allowed": bool, "role": str | None, "connectors_allowed": bool}

``workspaces.check_memberships`` / ``workspaces.check_capabilities`` ask the
same questions for many users of one workspace (``user_ids``) in a constant
number of queries; each item of their ``results`` is the single answer plus
``user_id``. ``workspaces.user_workspaces`` lists a user's workspaces with
their ``connectors_allowed`` switch.

``connectors_allowed`` (0.42) is the workspace's
``settings.security.connectors_allowed`` (absent = true) and is in EVERY
per-(workspace, user) answer, member or not: a consumer treats ``false`` as
"not a member" for a request a connected application makes on a member's
behalf, and an answer without the field as no verdict.

The providers mirror the internal HTTP endpoint
(:class:`stapel_workspaces.views.InternalMembershipView`): only *accepted*,
*non-suspended* memberships count (suspension closes access to the org
entirely — org-program spec §C3). ``capabilities`` carries the member role's *granted*
strings verbatim (wildcards like ``"*"`` / ``"members.*"`` included) — the
consumer-side matcher (``stapel_core.django.workspaces``) resolves them;
``workspaces.check_capability`` is the server-side resolution for a single
capability.
"""

from stapel_core.comm import register_function

CHECK_MEMBERSHIP = "workspaces.check_membership"
CHECK_CAPABILITY = "workspaces.check_capability"
#: The workspace-AGNOSTIC question: "does this user hold a mandate anywhere".
#: Both providers above are workspace-scoped, so neither could answer it, and
#: a sibling service that does not embed this app had no way to tell a guest
#: from a member. Name and payload are core's contract
#: (``stapel_core.django.mandate.MANDATE_FUNCTION``); this is its answering half.
CHECK_MANDATE = "workspaces.check_mandate"
#: Batch forms of the two workspace-scoped checks (0.42): many users, one
#: workspace, a constant number of queries — for fan-out.
CHECK_MEMBERSHIPS = "workspaces.check_memberships"
CHECK_CAPABILITIES = "workspaces.check_capabilities"
#: A user's workspaces with their connectors switch (0.42).
USER_WORKSPACES = "workspaces.user_workspaces"

#: Ceiling on ``user_ids`` in one batch call.
BATCH_MAX_IDS = 1000

# Kept in sync with schemas/functions/workspaces.check_membership.json
# (the schemas/ autoloader registers the file too; passing it here makes
# validation work even without the autoloader).
CHECK_MEMBERSHIP_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": CHECK_MEMBERSHIP,
    "type": "object",
    "required": ["workspace_id", "user_id"],
    "properties": {
        "workspace_id": {"type": "string", "format": "uuid"},
        "user_id": {"type": "string", "format": "uuid"},
    },
    "additionalProperties": False,
}

# Kept in sync with schemas/functions/workspaces.check_capability.json.
CHECK_CAPABILITY_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": CHECK_CAPABILITY,
    "type": "object",
    "required": ["workspace_id", "user_id", "capability"],
    "properties": {
        "workspace_id": {"type": "string", "format": "uuid"},
        "user_id": {"type": "string", "format": "uuid"},
        "capability": {"type": "string", "minLength": 1},
    },
    "additionalProperties": False,
}


# Kept in sync with schemas/functions/workspaces.check_mandate.json.
CHECK_MANDATE_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": CHECK_MANDATE,
    "type": "object",
    "required": ["user_id"],
    "properties": {
        "user_id": {"type": "string", "format": "uuid"},
    },
    "additionalProperties": False,
}


_USER_IDS = {
    "type": "array",
    "items": {"type": "string", "format": "uuid"},
    "maxItems": BATCH_MAX_IDS,
}

# Kept in sync with schemas/functions/workspaces.check_memberships.json.
CHECK_MEMBERSHIPS_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": CHECK_MEMBERSHIPS,
    "type": "object",
    "required": ["workspace_id", "user_ids"],
    "properties": {
        "workspace_id": {"type": "string", "format": "uuid"},
        "user_ids": _USER_IDS,
    },
    "additionalProperties": False,
}

# Kept in sync with schemas/functions/workspaces.check_capabilities.json.
CHECK_CAPABILITIES_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": CHECK_CAPABILITIES,
    "type": "object",
    "required": ["workspace_id", "user_ids", "capability"],
    "properties": {
        "workspace_id": {"type": "string", "format": "uuid"},
        "user_ids": _USER_IDS,
        "capability": {"type": "string", "minLength": 1},
    },
    "additionalProperties": False,
}

# Kept in sync with schemas/functions/workspaces.user_workspaces.json.
USER_WORKSPACES_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": USER_WORKSPACES,
    "type": "object",
    "required": ["user_id"],
    "properties": {
        "user_id": {"type": "string", "format": "uuid"},
    },
    "additionalProperties": False,
}


def check_mandate(payload: dict) -> dict:
    """Provider for ``workspaces.check_mandate``.

    Payload: ``{"user_id": str}``
    Returns: ``{"has_mandate": bool}``

    Same predicate the module's own guest surface uses
    (:func:`permissions.has_active_mandate`): accepted, non-suspended, in a
    workspace that is not soft-deleted. False here means the caller is a
    *guest* — a real account holding no mandate anywhere — which is a verdict.
    A caller that cannot reach this provider gets no verdict at all, and core
    turns that into 503 rather than into this False.
    """
    from .permissions import has_active_mandate_for_id

    return {"has_mandate": has_active_mandate_for_id(payload["user_id"])}


def check_membership(payload: dict) -> dict:
    """Provider for ``workspaces.check_membership``.

    Payload: ``{"workspace_id": str, "user_id": str}``
    Returns: ``{"is_member": bool, "role": str | None, "capabilities": [str],
    "connectors_allowed": bool}``

    ``capabilities`` (additive, 0.6) lists the granted capability strings of
    the member's role — raw registry values, wildcards included.
    """
    from .permissions import get_membership

    # Through the admission seam, not around it: this is another service
    # asking "may this person act here", and a workspace whose require_mfa
    # policy has not been proven for them must answer no here too (WORK-01).
    # The predicate is unchanged — get_membership selects active().
    member = get_membership(payload["workspace_id"], payload["user_id"])
    return _membership_answer(member, _connectors(payload["workspace_id"], member))


def check_capability(payload: dict) -> dict:
    """Provider for ``workspaces.check_capability``.

    Payload: ``{"workspace_id": str, "user_id": str, "capability": str}``
    Returns: ``{"allowed": bool, "role": str | None, "connectors_allowed": bool}``

    One membership read (the same :func:`permissions.get_membership` that
    :func:`permissions.require_capability` makes), then the registry.
    """
    from .permissions import get_membership

    member = get_membership(payload["workspace_id"], payload["user_id"])
    return _capability_answer(
        member, payload["capability"], _connectors(payload["workspace_id"], member)
    )


def _connectors(workspace_id, member) -> bool:
    """``connectors_allowed`` for one answer: off the member's workspace row
    when there is one (no query), else read by id (true when none)."""
    from .services import connectors_allowed_for

    if member is not None:
        return connectors_allowed_for(member.workspace)
    return connectors_allowed_for(workspace_id)


def _membership_answer(member, connectors_allowed: bool) -> dict:
    """The per-(workspace, user) membership verdict — one shape for the
    single and the batch Function."""
    from .capabilities import capabilities_for

    if member is None:
        return {
            "is_member": False, "role": None, "capabilities": [],
            "connectors_allowed": connectors_allowed,
        }
    return {
        "is_member": True,
        "role": member.role,
        "capabilities": capabilities_for(member.role),
        "connectors_allowed": connectors_allowed,
    }


def _capability_answer(member, capability: str, connectors_allowed: bool) -> dict:
    """The per-(workspace, user) capability verdict — one shape for the
    single and the batch Function."""
    from .capabilities import role_has_capability

    allowed = member is not None and role_has_capability(member.role, capability)
    return {
        "allowed": allowed,
        "role": member.role if member is not None else None,
        "connectors_allowed": connectors_allowed,
    }


def _batch_ids(payload: dict) -> list:
    """The requested user ids, de-duplicated, in the order given.

    The ceiling is enforced here as well as in the schema: a host may switch
    payload validation off (``STAPEL_COMM["VALIDATE_SCHEMAS"]``), and the
    bound on the work one call can ask for is not a schema nicety.
    """
    raw_ids = payload.get("user_ids") or []
    if len(raw_ids) > BATCH_MAX_IDS:
        raise ValueError(
            f"user_ids: at most {BATCH_MAX_IDS} ids per call, got {len(raw_ids)}"
        )
    seen: dict = {}
    for raw in raw_ids:
        seen.setdefault(str(raw), None)
    return list(seen)


def _canonical_of(ids: list) -> dict:
    """``{id as given: canonical user id}`` for every valid id."""
    from .permissions import _user_keys

    return {
        raw: key for key, spellings in _user_keys(ids).items() for raw in spellings
    }


def check_memberships(payload: dict) -> dict:
    """Provider for ``workspaces.check_memberships`` — the batch form.

    Payload: ``{"workspace_id": str, "user_ids": [str, ...]}``
    Returns::

        {"workspace_id": str, "connectors_allowed": bool,
         "results": [{"user_id": str, "is_member": bool, "role": str | None,
                      "capabilities": [str], "connectors_allowed": bool}, ...]}

    Each result is exactly what ``workspaces.check_membership`` answers for
    that user, plus ``user_id``; one result per distinct id, in the order
    given. A constant number of queries (see
    :func:`permissions._admitted_members` for the MFA door's one exception).
    """
    from .permissions import _admitted_members
    from .services import connectors_allowed_for

    workspace_id = payload["workspace_id"]
    ids = _batch_ids(payload)
    admitted = _admitted_members(workspace_id, ids)
    canonical = _canonical_of(ids)
    connectors = _batch_connectors(workspace_id, admitted, connectors_allowed_for)
    return {
        "workspace_id": str(workspace_id),
        "connectors_allowed": connectors,
        "results": [
            {
                "user_id": raw,
                **_membership_answer(admitted.get(canonical.get(raw)), connectors),
            }
            for raw in ids
        ],
    }


def check_capabilities(payload: dict) -> dict:
    """Provider for ``workspaces.check_capabilities`` — the batch form.

    Payload: ``{"workspace_id": str, "user_ids": [str, ...], "capability": str}``
    Returns::

        {"workspace_id": str, "capability": str, "connectors_allowed": bool,
         "results": [{"user_id": str, "allowed": bool, "role": str | None,
                      "connectors_allowed": bool}, ...]}

    Each result is exactly what ``workspaces.check_capability`` answers for
    that user, plus ``user_id`` (``role`` included for a member who lacks the
    capability, as there).
    """
    from .permissions import _admitted_members
    from .services import connectors_allowed_for

    workspace_id = payload["workspace_id"]
    capability = payload["capability"]
    ids = _batch_ids(payload)
    admitted = _admitted_members(workspace_id, ids)
    canonical = _canonical_of(ids)
    connectors = _batch_connectors(workspace_id, admitted, connectors_allowed_for)
    return {
        "workspace_id": str(workspace_id),
        "capability": capability,
        "connectors_allowed": connectors,
        "results": [
            {
                "user_id": raw,
                **_capability_answer(
                    admitted.get(canonical.get(raw)), capability, connectors
                ),
            }
            for raw in ids
        ],
    }


def _batch_connectors(workspace_id, admitted: dict, connectors_allowed_for) -> bool:
    """One workspace, one switch: read off an admitted row when the batch
    has one, else by id."""
    for member in admitted.values():
        return connectors_allowed_for(member.workspace)
    return connectors_allowed_for(workspace_id)


def user_workspaces(payload: dict) -> dict:
    """Provider for ``workspaces.user_workspaces``.

    Payload: ``{"user_id": str}``
    Returns: ``{"workspaces": [{"id": str, "name": str, "type": str,
    "connectors_allowed": bool}, ...]}``

    The workspaces the public list (``GET /``) shows this user — active
    memberships in live workspaces, same order — with each one's switch, so
    a service rendering a consent screen needs no HTTP round trip. A
    workspace with the switch off is listed, flagged, never hidden. Reads
    only: it never applies the landing policy the list endpoint may apply.
    """
    from .services import connectors_allowed_for, user_workspace_memberships

    return {
        "workspaces": [
            {
                "id": str(m.workspace_id),
                "name": m.workspace.name,
                "type": m.workspace.type,
                "connectors_allowed": connectors_allowed_for(m.workspace),
            }
            for m in user_workspace_memberships(payload["user_id"])
        ]
    }


def register() -> None:
    """Register this module's Function providers.

    Idempotent: re-registering the *same* handler object is a no-op, so
    AppConfig.ready() may run more than once without raising.
    """
    register_function(CHECK_MEMBERSHIP, check_membership, schema=CHECK_MEMBERSHIP_SCHEMA)
    register_function(CHECK_CAPABILITY, check_capability, schema=CHECK_CAPABILITY_SCHEMA)
    register_function(CHECK_MANDATE, check_mandate, schema=CHECK_MANDATE_SCHEMA)
    register_function(
        CHECK_MEMBERSHIPS, check_memberships, schema=CHECK_MEMBERSHIPS_SCHEMA
    )
    register_function(
        CHECK_CAPABILITIES, check_capabilities, schema=CHECK_CAPABILITIES_SCHEMA
    )
    register_function(USER_WORKSPACES, user_workspaces, schema=USER_WORKSPACES_SCHEMA)
