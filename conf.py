"""Settings namespace for stapel-workspaces.

Everything a host project previously had to fork is an override here::

    STAPEL_WORKSPACES = {
        # add product roles / override built-ins without touching the lib
        # (merge-registry, last-wins per role key — same canon as
        # STAPEL_NOTIFICATIONS["TYPES"]):
        "ROLES": {
            "secretary": {"rank": 250, "capabilities": [
                "workspace.view", "members.view", "members.remove",
                "meetings.spotlight", "meetings.kick",
            ]},
        },
        # raise the step-up level of individual capabilities
        # ("standard" | "high"), merged over capabilities.BUILTIN_CAPABILITY_LEVELS:
        "CAPABILITY_LEVELS": {"records.purge": "high"},
        # invitation link lifetime
        "INVITATION_TTL_DAYS": 7,
        # DRF throttle rate for the AllowAny invitation endpoints
        # (None disables throttling)
        "INVITATION_THROTTLE": "30/min",
        # seconds one invited address must wait between letters
        # (0 or None disables the cooldown)
        "INVITATION_RESEND_COOLDOWN_SECONDS": 600,
        # mint a fresh token on resend, killing the link already in the
        # invitee's mailbox (off by default — see the key's note below)
        "INVITATION_ROTATE_TOKEN_ON_RESEND": False,
        # credits debited per provisioned org user (0 = free)
        "PROVISION_USER_CREDITS": 0,
        # landing-mandate policy for an un-invited ("street") registration —
        # "personal" (default, back-compat) or "none" (closed-organization:
        # a fresh account is a guest until invited). See
        # services.resolve_landing_workspace.
        "STREET_LANDING_MODE": "personal",
    }

Resolution per key: STAPEL_WORKSPACES dict → env → default.
"""
from stapel_core.conf import AppSettings

#: AppSettings-shaped literal dict (capability-config.md §2): a top-level
#: DEFAULTS lets the capabilities.json emitter introspect axis keys/kinds
#: without re-parsing the AppSettings() call.
DEFAULTS = {
    # Role registry overlay, merged OVER capabilities.BUILTIN_ROLES
    # (last-wins per role key; an entry replaces the builtin entry whole).
    # {"<role>": {"rank": int, "capabilities": ["<domain>.<action>", ...]}}
    "ROLES": {},
    # Capability step-up levels overlay, merged over
    # capabilities.BUILTIN_CAPABILITY_LEVELS. {"<capability>": "standard"|"high"}
    "CAPABILITY_LEVELS": {},
    # Invitation link lifetime in days.
    "INVITATION_TTL_DAYS": 7,
    # DRF throttle rate (ScopedRateThrottle syntax, e.g. "30/min") for the
    # AllowAny invitation endpoints — GET invitations/<token> preview and
    # POST invitations/<token>/claim. The token is a bearer secret, but a
    # public endpoint still needs an enumeration backstop (spec §B2).
    # None disables throttling.
    "INVITATION_THROTTLE": "30/min",
    # Seconds that must pass before an invited address can be mailed about
    # its invitation again. 0 or None disables the cooldown.
    #
    # NOT a DRF rate like INVITATION_THROTTLE above, and the difference is
    # the point: a scoped DRF throttle counts requests per CALLER (user or
    # IP), which is the right shape for the AllowAny claim/preview endpoints
    # and the wrong shape here. The thing being protected on resend is not
    # this service's capacity — it is somebody else's INBOX. Ten admins
    # holding `members.invite`, or one admin on ten sessions, are ten
    # separate throttle buckets and one mailbox. So the clock lives on the
    # invited address (WorkspaceInvitation.last_sent_at, read across every
    # invitation for that address in the workspace), where the harm is.
    #
    # Before 0.23 there was neither a cooldown nor a record of the previous
    # send: POST invitations/<id>/resend could be driven in a loop, and each
    # pass mailed the address again (and, with rotation still on, churned
    # the credential). The default is 10 minutes, matching the cooldown the
    # room-invite path in a client product already carries — one number
    # for "how often may we mail the same person about the same thing".
    "INVITATION_RESEND_COOLDOWN_SECONDS": 600,
    # Whether a resend mints a NEW token and kills the old link.
    #
    # Default False, reversing the pre-0.23 hardcoded behaviour, and the
    # reason belongs here rather than in a commit message:
    #
    # * A resend goes to the SAME address as the original letter. Rotation
    #   therefore does not narrow the credential's exposure at all — it
    #   moves it from one letter in that mailbox to another letter in the
    #   same mailbox. The old argument ("a resend means nobody knows where
    #   the first copy went") does not survive contact with the fact that
    #   the second copy goes exactly where the first one did.
    # * It has a real cost the other way round. The overwhelmingly common
    #   resend is "they say it never arrived" — and then the invitee finds
    #   the first letter (spam folder, threaded client, a colleague's
    #   forward) and clicks it. With rotation that link answers
    #   `error.404.invitation_not_found`, which reads to the person as "the
    #   invitation was cancelled" rather than "you clicked the older of two
    #   identical letters".
    # * When a token IS believed to have leaked, the answer is not a resend:
    #   it is revoke + invite again, which already exists, mints a genuinely
    #   new invitation and leaves a `revoked_by` audit trail.
    #
    # Deployments that want the old behaviour (a strict org where every
    # resend must invalidate its predecessor) set this True; nothing else
    # changes, and the cooldown above bounds how often it can happen either
    # way. The invite token never appears in any API response, so this key
    # changes no response body — only whether a link already in somebody's
    # mailbox keeps working.
    "INVITATION_ROTATE_TOKEN_ON_RESEND": False,
    # Credits debited per provisioned org user (0 = free).
    "PROVISION_USER_CREDITS": 0,
    # Whether this deployment may run its plan ceilings WITHOUT billing.
    #
    # Default False, and the reason is that the seam cannot tell the two
    # situations apart. When `billing.check_entitlement` raises a comm
    # wiring error, that error means "nothing answered" — and "nothing
    # answered" is what a deployment that never bought billing looks like
    # AND what a billing service that crashed, scaled to zero, lost its
    # FUNCTION_ROUTES entry or sits behind a gateway rendering JSON 404s
    # looks like. Treating the pair as "unlimited" made an outage the most
    # generous plan on the price list: every seat ceiling, every org
    # gate and every per-user debit evaporated, and the loudest artifact
    # anywhere on that path was a debug log.
    #
    # So the wiring errors now refuse (503, `error.503.billing_unavailable`)
    # and a deployment that genuinely has no billing says so once, here.
    # "I do not sell seats" is a fact only the operator knows; no probe can
    # infer it, because in the split-repo topology billing is legitimately
    # absent from THIS service's INSTALLED_APPS whether it exists or not.
    "ALLOW_UNBILLED": False,
    # Whether the workspace.provisioned_account letter carries the
    # server-generated initial password.
    #
    # Default False, and the reason belongs here. A provisioned account's
    # password is a credential the org owns until first login; putting it
    # in an email leaves it sitting in a mailbox (and in every mail hop's
    # logs) for the life of that mailbox, which is exactly the exposure the
    # first-login policy is meant to close in one use. The letter still
    # goes out — username, workspace, login URL — and the password reaches
    # the administrator once, in the provisioning response, to hand over on
    # a channel they choose.
    #
    # A deployment whose provisioned users have no other channel at all
    # (no phone, no in-person handover) sets this True and accepts the
    # trade. The real answer is a one-time activation link instead of a
    # password, which needs an issuance seam stapel-auth does not publish
    # yet (WORK-03).
    "PROVISION_EMAIL_INITIAL_PASSWORD": False,
    # How long one invitation login grant stays "live" here, in seconds.
    #
    # The claim endpoint mints a single-use grant in auth for an address
    # with no account yet. Auth's own grant expires in 15 minutes; this key
    # is how long THIS side refuses to mint another one for the same
    # invitation, so a leaked invite link cannot be replayed into an
    # unbounded supply of grants. Past the window a genuine "the email
    # never arrived" retry works again. 0 disables the limit.
    "INVITATION_LOGIN_GRANT_TTL_SECONDS": 900,
    # Mandate axis for an un-invited ("street") registration — the policy
    # `resolve_landing_workspace(user, origin=...)` reads for every origin
    # OTHER than "invited" (org-program #85, mandate-model vardict 2026-08-03).
    # * "personal" (default — back-compat): the pre-#85 behavior, unchanged
    #   for every existing deployment that does not set this key. A fresh
    #   account gets its own Personal workspace and is its OWNER — this is
    #   the OSS/demo-cloud shape (self-serve signup, no invitation needed).
    # * "none": a fresh account lands with NO workspace at all — a
    #   registered account is a "guest" (see permissions.is_guest) until an
    #   existing organization invites it. This is the closed-organization
    #   shape; a host switches to it deliberately, it is never silently
    #   turned on by a version bump.
    "STREET_LANDING_MODE": "personal",
    # Whether the workspace LIST also applies the street landing policy.
    # Off by default. On, a caller with no membership rows at all (in any
    # state) gets ``resolve_landing_workspace(user, origin="street")`` before
    # the list is read, so a fresh account's first read never comes back
    # empty while the ``user.registered`` subscriber is still on its way.
    # The subscriber is asynchronous: a client that reads the list right
    # after signup races it, and a client that settled on "no workspace"
    # stays there. The subscriber and this read share one serialised,
    # idempotent primitive, so whichever runs second finds the first one's
    # workspace. Leave it off where some registrations must NOT get a
    # personal workspace (an in-process subscriber that passes
    # ``origin="invited"``): the list cannot know that origin.
    #
    # This read is also the only path for an account whose registration
    # emits no ``user.registered`` at all; a host whose auth has such paths
    # turns it on.
    "ENSURE_LANDING_ON_LIST": False,
    # Whether this library subscribes ``user.registered`` in-process
    # (``@on_action``) and applies the street landing policy to every new
    # account, the same work the ``consume_auth_events`` command does on a
    # broker. On by default: on the in-process bus nothing runs that command,
    # and without the subscriber a fresh account of a monolith has no
    # workspace. Turn it off when the project subscribes ``user.registered``
    # itself (for example to pass ``origin="invited"``).
    "LAND_ON_REGISTERED": True,
    # The instance's DEFAULT workspace id (a uuid string), or "" for none.
    #
    # Without it a client has no way to know which workspace to open, and the
    # ones that guessed guessed badly: a client frontend took
    # `workspaces[0]` — literally the first row of a list ordered by
    # `-last_accessed_at` — so a person who belonged to two spaces landed in
    # whichever they had touched last. Measured 2026-08-06: the owner's four
    # pending invitations sat in the org space while the screen showed his
    # PERSONAL one, and read as "the owner cannot see his own invitations".
    #
    # This key names the answer once, on the server, so every client resolves
    # it the same way. It is a DEFAULT, not a cage: a person still switches
    # spaces, and their explicit choice wins over it.
    #
    # Exposed to clients through the workspace list response, and ONLY when
    # the caller actually holds an active membership in it — pointing a client
    # at a space it cannot open would trade one wrong screen for another.
    "DEFAULT_WORKSPACE_ID": "",
    # WHO MAY CREATE A WORKSPACE. "" (default) means "derive it from
    # STREET_LANDING_MODE", which is where the question actually comes from:
    #
    # * "open" — anyone with an account. The public-cloud shape, and what
    #   `STREET_LANDING_MODE="personal"` implies: an instance that mints a
    #   personal workspace for every signup has already answered "yes";
    # * "instance_owner" — only the OWNER of the instance's default workspace
    #   (see `instance_owner_ids`). The private-cloud shape, and what any
    #   non-personal landing mode implies: on an instance where entry is by
    #   invitation, a member who could mint their own org would step outside
    #   the org they were invited into. Everyone else still SWITCHES between
    #   the spaces they are in — this restricts creation, not choice;
    # * "closed" — nobody, through the API. Spaces are provisioned by an
    #   operator (`manage.py workspaces_provision_space`) and by nothing else.
    #
    # Derived rather than defaulted to a literal because the two axes answer
    # the same product question, and a deployment that switched to a closed
    # landing mode and kept an "open" creation policy would have a private
    # cloud whose members can each spin up their own org — a gap nobody would
    # notice until it was populated. An explicit value always wins.
    "WORKSPACE_CREATE_POLICY": "",
    # WHERE THE MEMBERSHIP JOURNAL GOES — callable(stream, payload, *,
    # project, container), the same sink contract the privilege gateway's
    # STAPEL_GATEWAY["AUDIT_SINK"] uses, so one custom sink (a SIEM
    # shipper, a syslog writer) can serve both seams. The default appends
    # to stapel_core.eventstore and flushes; see audit.eventstore_sink for
    # why the flush is part of the contract here. A deployment that swaps
    # the sink away from the event store takes over serving the history
    # too: GET <workspace_id>/audit reads the event store and only the
    # event store.
    "AUDIT_SINK": "stapel_workspaces.audit.eventstore_sink",
    # The event-store stream membership history is written to and read
    # from. One stream per journal, not per workspace: the workspace is a
    # payload field (`workspace_id`) the read side filters on, the way
    # every other stream consumer slices. Retention/rollup/backends key on
    # this name via STAPEL_EVENTSTORE (RETENTION, ROUTES).
    "AUDIT_STREAM": "workspace.audit",
    # ── Storage accounting (Workspace.storage_used_bytes) ─────────────
    # Comm Function answering a workspace's stored bytes as
    # {"bytes_total": int}; `manage.py reconcile_storage_usage` sets the
    # counter to its answer. A NAME, not an import: the owner of the bytes is
    # another module. "" disables reconciliation.
    "STORAGE_USAGE_FUNCTION": "docs.usage",
    # Days an applied `document.storage_changed` event id is remembered for
    # redelivery dedupe. Longer than any outbox/broker redelivery window;
    # `reconcile_storage_usage` prunes older receipts.
    "STORAGE_DELTA_RECEIPT_DAYS": 30,
    # ── Membership entry: phone invitations, join codes, join requests ─
    # Host seam run INSIDE the transaction that accepts an invitation,
    # after the membership row exists: callable(*, invitation, member,
    # user, created) -> None. `invitation.payload` is the opaque data the
    # inviter attached; `created` is False when the account was already a
    # member. Raise `stapel_workspaces.hooks.HookRefused(error_key, ...)` to
    # refuse with that error, anything else to fail: either way the
    # acceptance and the membership roll back with it. None = no hook.
    "INVITATION_ACCEPT_HOOK": None,
    # Host seam run on submit, before the request row is written:
    # callable(*, workspace, user, payload) -> dict | None. Returns the
    # payload to store (None keeps it as sent); raises HookRefused to
    # answer the requester with the host's own error key. None = any JSON
    # object within PAYLOAD_MAX_BYTES is stored as sent.
    "JOIN_REQUEST_VALIDATOR": None,
    # Host seam run INSIDE the approval transaction, after the membership
    # row exists: callable(*, join_request, member, actor, created) -> None.
    # Same refusal/rollback contract as INVITATION_ACCEPT_HOOK.
    "JOIN_REQUEST_APPROVE_HOOK": None,
    # Ceiling for the serialized size of an invitation or join request
    # payload. The payload is opaque here, so the only thing this module
    # can bound is how much of it a caller may make it store.
    "PAYLOAD_MAX_BYTES": 4096,
    # Length of a minted join code (letters and digits without the
    # look-alikes 0/O/1/I/L). 8 characters of a 31-symbol alphabet is
    # ~8.5e11 codes; the lookup is throttled below on top of that.
    "JOIN_CODE_LENGTH": 8,
    # DRF throttle rate (per account) for the join-code lookup and the
    # join-request submit — the enumeration backstop for a code a person
    # types by hand. None disables throttling.
    "JOIN_CODE_THROTTLE": "10/min",
    # Role a join request is approved with when the approver names none.
    "JOIN_REQUEST_DEFAULT_ROLE": "member",
    # ── Route axes: which surfaces this deployment serves ─────────────
    # A surface whose axis is off is not mounted (404, absent from the
    # OpenAPI schema) and GET v1/capabilities reports it false. The
    # membership-entry axes (phone invitations, my invitations, join codes)
    # are off until the host turns them on; the rest are on.
    # Booleans: settings only, never read from the environment (no_env).
    # Email invitations: invite, the admin invitation list and its actions,
    # the token-addressed accept / preview / decline / claim.
    "WORKSPACES_INVITATIONS": True,
    # Phone invitations: the `phones` field of POST <ws>/members/invite.
    # Off, the field is not in the serializer, a request carrying phones is
    # refused, and no phone invitation is created or texted. Needs
    # WORKSPACES_INVITATIONS.
    "WORKSPACES_PHONE_INVITATIONS": False,
    # GET me/invitations and POST me/invitations/<id>/accept: invitations
    # found by the caller's verified address, without the link. Needs
    # WORKSPACES_INVITATIONS.
    "WORKSPACES_MY_INVITATIONS": False,
    # Join codes and join requests. Off, a stored Workspace.join_code
    # admits nobody.
    "WORKSPACES_JOIN_CODES": False,
    # POST <ws>/members/provision and the administrative password reset.
    "WORKSPACES_PROVISIONING": True,
    # internal/... service-to-service routes. Core's workspaces client and
    # its preflight probe call them in a split deployment: leave on unless
    # nothing calls them.
    "WORKSPACES_INTERNAL_API": True,
}

#: The route axes (see DEFAULTS). Booleans read from settings only.
SURFACE_AXES = (
    "WORKSPACES_INVITATIONS",
    "WORKSPACES_PHONE_INVITATIONS",
    "WORKSPACES_MY_INVITATIONS",
    "WORKSPACES_JOIN_CODES",
    "WORKSPACES_PROVISIONING",
    "WORKSPACES_INTERNAL_API",
)

#: The three answers `WORKSPACE_CREATE_POLICY` may take, plus "" for derived.
CREATE_POLICY_OPEN = "open"
CREATE_POLICY_INSTANCE_OWNER = "instance_owner"
CREATE_POLICY_CLOSED = "closed"
CREATE_POLICIES = frozenset(
    {CREATE_POLICY_OPEN, CREATE_POLICY_INSTANCE_OWNER, CREATE_POLICY_CLOSED}
)

workspaces_settings = AppSettings(
    "STAPEL_WORKSPACES",
    defaults=DEFAULTS,
    import_strings=(
        "AUDIT_SINK",
        "INVITATION_ACCEPT_HOOK",
        "JOIN_REQUEST_VALIDATOR",
        "JOIN_REQUEST_APPROVE_HOOK",
    ),
    # The sink decides what code runs on every membership transition — a
    # stray same-named env var must never swap it silently (the gateway
    # applies the same rule to its AUDIT_SINK).
    # ALLOW_UNBILLED joins it for the same reason one step further out: it
    # is the only key here that can turn an outage back into unlimited
    # plan, its name is generic enough to collide in a shared pod, and it
    # can only ever be flipped ON by a stray value. "This instance sells
    # nothing" is a deployment declaration, so it is stated in settings.
    # The three membership-entry hooks are code that runs inside membership
    # transactions: settings only, same as AUDIT_SINK.
    # The route axes decide what the deployment serves; an env string
    # "false" is truthy, so they are settings only as well.
    no_env=(
        "AUDIT_SINK",
        "ALLOW_UNBILLED",
        "INVITATION_ACCEPT_HOOK",
        "JOIN_REQUEST_VALIDATOR",
        "JOIN_REQUEST_APPROVE_HOOK",
    ) + SURFACE_AXES,
)


def axis_on(key: str) -> bool:
    """Whether route axis *key* (one of :data:`SURFACE_AXES`) is on."""
    return bool(getattr(workspaces_settings, key))


def phone_invitations_on() -> bool:
    """Phone invitations may be created and texted (WORKSPACES_PHONE_INVITATIONS)."""
    return axis_on("WORKSPACES_PHONE_INVITATIONS")


def join_codes_on() -> bool:
    """A join code admits anybody at all (WORKSPACES_JOIN_CODES)."""
    return axis_on("WORKSPACES_JOIN_CODES")


def my_invitations_on() -> bool:
    """Invitations are found by the caller's address (WORKSPACES_MY_INVITATIONS)."""
    return axis_on("WORKSPACES_MY_INVITATIONS")

#: Values an environment variable may spell "yes" with. AppSettings resolves
#: env vars as raw strings (it has no per-key type), and ``bool("false")`` is
#: True — a deployment that set ``INVITATION_ROTATE_TOKEN_ON_RESEND=false``
#: would get rotation. Anything not in this set is False.
_TRUTHY = {"1", "true", "yes", "on"}


def resend_cooldown_seconds() -> int:
    """``INVITATION_RESEND_COOLDOWN_SECONDS`` as an int; 0 when disabled.

    Accepts the int a settings dict carries and the string an environment
    variable carries (AppSettings does no coercion — see
    :data:`_TRUTHY`). A value that is neither is 0 here and an E009 from
    ``checks.check_invitation_resend_cooldown``, which is the loud half:
    silently defaulting a broken rate limit to "off" is how a deployment
    ends up believing it has one.
    """
    value = workspaces_settings.INVITATION_RESEND_COOLDOWN_SECONDS
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, int):
        return max(0, value)
    try:
        return max(0, int(str(value).strip()))
    except (TypeError, ValueError):
        return 0


def email_initial_password() -> bool:
    """``PROVISION_EMAIL_INITIAL_PASSWORD`` as a bool (see that key)."""
    value = workspaces_settings.PROVISION_EMAIL_INITIAL_PASSWORD
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY
    return bool(value)


def login_grant_ttl_seconds() -> int:
    """``INVITATION_LOGIN_GRANT_TTL_SECONDS`` as an int; 0 when disabled.

    Same string/int tolerance as :func:`resend_cooldown_seconds` — an env
    var arrives as text and a mis-typed limit must not silently become "no
    limit at all".
    """
    value = workspaces_settings.INVITATION_LOGIN_GRANT_TTL_SECONDS
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, int):
        return max(0, value)
    try:
        return max(0, int(str(value).strip()))
    except (TypeError, ValueError):
        return 0


def allow_unbilled() -> bool:
    """``ALLOW_UNBILLED`` as a bool (see that key).

    Goes through :data:`_TRUTHY` like every other boolean here: this one
    decides whether an unreachable billing service means "unlimited", so an
    operator who writes ``ALLOW_UNBILLED=false`` in the environment must get
    False rather than the True that ``bool("false")`` would hand them.
    """
    value = workspaces_settings.ALLOW_UNBILLED
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY
    return bool(value)


def rotate_token_on_resend() -> bool:
    """``INVITATION_ROTATE_TOKEN_ON_RESEND`` as a bool (see that key)."""
    value = workspaces_settings.INVITATION_ROTATE_TOKEN_ON_RESEND
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY
    return bool(value)


def land_on_registered() -> bool:
    """``LAND_ON_REGISTERED`` as a bool (see that key)."""
    value = workspaces_settings.LAND_ON_REGISTERED
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY
    return bool(value)


def ensure_landing_on_list() -> bool:
    """``ENSURE_LANDING_ON_LIST`` as a bool (see that key)."""
    value = workspaces_settings.ENSURE_LANDING_ON_LIST
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY
    return bool(value)


def workspace_create_policy() -> str:
    """The effective ``WORKSPACE_CREATE_POLICY`` — one of :data:`CREATE_POLICIES`.

    Empty (the default) derives it from ``STREET_LANDING_MODE``: ``personal``
    is a public cloud and answers ``open``, anything else is a closed instance
    and answers ``instance_owner``. See the key's own comment for why the
    derivation exists rather than a literal default.

    An unrecognized value resolves to ``instance_owner`` — the restrictive
    answer — and is an E010 from ``checks.check_workspace_create_policy``.
    Degrading a misspelled policy to "open" would silently hand every member
    of a private cloud the ability to found their own org, which is exactly
    the failure this key exists to prevent; the loud half is the check.
    """
    raw = str(workspaces_settings.WORKSPACE_CREATE_POLICY or "").strip().lower()
    if not raw:
        landing = str(workspaces_settings.STREET_LANDING_MODE or "personal").strip()
        return CREATE_POLICY_OPEN if landing == "personal" else CREATE_POLICY_INSTANCE_OWNER
    if raw not in CREATE_POLICIES:
        return CREATE_POLICY_INSTANCE_OWNER
    return raw


def _positive_int(value, fallback: int) -> int:
    if isinstance(value, bool) or value is None:
        return fallback
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return fallback
    return number if number > 0 else fallback


def payload_max_bytes() -> int:
    """``PAYLOAD_MAX_BYTES`` as a positive int (4096 when unusable)."""
    return _positive_int(workspaces_settings.PAYLOAD_MAX_BYTES, 4096)


def join_code_length() -> int:
    """``JOIN_CODE_LENGTH`` clamped to 6..32 (8 when unusable)."""
    return min(32, max(6, _positive_int(workspaces_settings.JOIN_CODE_LENGTH, 8)))


__all__ = [
    "SURFACE_AXES",
    "axis_on",
    "phone_invitations_on",
    "join_codes_on",
    "my_invitations_on",
    "payload_max_bytes",
    "join_code_length",
    "workspaces_settings",
    "email_initial_password",
    "login_grant_ttl_seconds",
    "resend_cooldown_seconds",
    "rotate_token_on_resend",
    "ensure_landing_on_list",
    "workspace_create_policy",
    "CREATE_POLICY_OPEN",
    "CREATE_POLICY_INSTANCE_OWNER",
    "CREATE_POLICY_CLOSED",
    "CREATE_POLICIES",
]
