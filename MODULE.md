# stapel-workspaces — MODULE.md

Agent-facing map of this module: what it provides, its fork-free extension points, and
anti-patterns. Use it to classify a desired change as **app-layer override via an
extension point** vs **upstream contribution** (see `docs/stdlib-contribution-pipeline.md`
and system-design.md §8.6 in the Stapel monorepo). Stapel modules never import each
other; all cross-module communication goes through `stapel-core` (comm bus, signals,
registries). Everything below is verifiable against the code in this repo.

- Package: `stapel-workspaces` (PyPI), Python package `stapel_workspaces`, Django app label `workspaces`.
- Depends on `stapel-core` only (`>=0.3.0,<0.4`; plus DRF, drf-spectacular via core).
- This is the foundational tenancy service: workspace-scoped resources in other modules
  carry a `workspace_id` pointing at the `Workspace` row owned here.

## What this module provides

| Area | Contents |
|---|---|
| Models (`models.py`) | `Workspace` (UUID pk, `name`, unique `slug`, `type` personal\|work, `owner` FK `PROTECT`, JSON `settings`, `storage_used_bytes` / `storage_limit_bytes` default 5 GiB, soft-delete via `deleted_at`; `db_table workspaces_workspace`), `WorkspaceMember` (unique `(workspace, user)`, `role`, `invited_by`, `invited_at` / `accepted_at` / `last_accessed_at`, `display_name_hint` — a name HINT typed at invite/provision time, copied once at creation, never the canonical name (that lives in stapel-profiles); `db_table workspaces_member`), `WorkspaceInvitation` (email invite, unique single-use `token`, `expires_at`, `accepted_at` / `declined_at` / `revoked_at` — decline ≠ revoke; `display_name_hint` — the invite modal's optional "Имя" field, copied onto the member at accept; derived `status` property `pending|accepted|declined|revoked|expired` (`InvitationStatus`); `db_table workspaces_invitation`). **Lifecycle predicates live here and only here** — `MembershipQuerySet` (`.active()` accepted-and-not-suspended = may act; `.accepted()` suspended included, for surfaces that must report a suspended row and never for authorization; `.suspended(reason=…)`; `.holds_seat()` = billable, deliberately a separate name from `.active()` even while the rows coincide) and `InvitationQuerySet` (`.pending()` live/actionable, `.unresolved()` the clock-free compare-and-set target for accept/decline, `.accepted()`, `.never_accepted()` for GDPR erasure). Nine hand-written copies of "accepted AND not suspended" is what these replace; `tests/test_lifecycle_predicates.py` fails the build if the raw columns are filtered on anywhere outside `models.py`. The rule stops copies from drifting apart — it cannot tell whether the formula matches the business definition. 0.41: `Workspace.join_code`, invitation `phone` anchor + `payload`, `JoinRequest` and `WorkspaceMemberRemoval` — see "Membership entry" below. Enums: `WorkspaceType` (`personal`/`work`), `Role` (the BUILTIN four `owner`/`admin`/`member`/`viewer`; the effective role set is extensible via `STAPEL_WORKSPACES["ROLES"]`, role columns are `CharField(32)`) |
| Services (`services.py`) | `create_workspace()` (atomic; seeds OWNER membership, emits `workspace.created`, sends `workspace_member_changed`), `ensure_personal_workspace()` (get-or-create on first login; emits `workspace.personal.created` + `workspace.member_joined`), `resolve_landing_workspace(user, *, origin)` (org-program #85, mandate-model vardict 2026-08-03 — the canon landing-mandate policy: a no-op for `origin="invited"`; for any other origin, reads `STAPEL_WORKSPACES["STREET_LANDING_MODE"]` — `"personal"` default calls `ensure_personal_workspace`, `"none"` returns `None` so the account lands as a guest; an unrecognized mode value fails closed to `None`), `create_invitation()` (token with `INVITATION_TTL_DAYS` lifetime, default 7 days; optional `display_name` hint (the invite modal's "Name" field) stored as `display_name_hint`, never a canonical name; best-effort `request_notification(...)` via `stapel_core.notifications`, choosing between `workspace.invitation` and `workspace.invitation.new_user` on whether the invited address already has an account — the second letter's copy says the link creates the account, which is the only honest sentence for a stranger; 0.23, and the branch changes nothing else observable, so it is not an account-existence oracle), `accept_invitation()` (row-locked single-use token → membership; the invitation's `display_name_hint` is copied onto the membership ONLY on creation — re-accepting an existing membership never clobbers it; re-checks the `workspaces.members.max` entitlement, applies the org's CONFIGURED `provisioned_user_policies` to the joining account via `auth.apply_first_login_policies` inside the same transaction (#90 — fail-closed: an org that stated a precondition does not get a member who skipped it), emits `workspace.member_joined`, invalidates the cross-service membership cache, sends signal), `fetch_profile_display_names()` (best-effort — never an import — the `profiles.display_names` comm Function first, which serves BOTH topologies through one mechanism (in-process in a monolith, the configured route in a split deployment), then the legacy batch read of stapel-profiles' `POST /batch` via the flat-setting `PROFILES_SERVICE_URL`; `{}` when neither is reachable, so `MemberResponse.display_name` falls back to `display_name_hint`), the write half of that same seam (0.21 — over comm, not symbols): `check_display_name(value)` (asks stapel-profiles' `profiles.validate_display_name` what a name may contain and returns ITS `error.400.display_name_*` key or `None`; this module owns no copy of those rules) and `set_profile_display_name(user_id, name)` (calls `profiles.set_display_name`, the named write stapel-profiles publishes from 0.10, which owns the canon, the swap-aware `get_profile_model`, get-or-create and the `profile.changed` emission; returns `None` on success or the error key to answer with). **0.21 deleted the dotted-path seam** (`profiles_in_process` / `_profile_model` / `display_name_canon`): resolving a sibling's symbols through the app registry worked only where profiles was co-mounted, so the roster's name edit answered a permanent 503 in any split deployment — the fleet's only cross-module symbol resolution, and now zero (SWAP003), `decline_invitation()` (row-locked; the invitee's terminal "no", ≠ revoke), `revoke_invitation()` (#109 — the workspace's terminal "no"; same `select_for_update().unresolved()` compare-and-set as accept/decline, **persists the actor as `revoked_by`** (0.23 — until then it existed only in the emitted event, so a UI could show when an invitation was withdrawn and never by whom), emits `workspace.invitation_revoked` with the actor, frees the seat), `resend_invitation()` (#109 — restarts the TTL and re-mails as `workspace.invitation.reminder`; accepts an EXPIRED invitation on purpose, since a dead TTL is a delivery failure and the three stored terminal stamps are decisions. 0.23: **a cooldown** (`INVITATION_RESEND_COOLDOWN_SECONDS`, 10 min default) claimed inside the row lock, keyed on the invited ADDRESS (`last_sent_at` across every invitation for it in the workspace) rather than on the caller — before it there was no limit of any kind and one admin could drive unbounded mail at one address; and **no token rotation by default** (`INVITATION_ROTATE_TOKEN_ON_RESEND`, off), because the resend goes to the same mailbox the first link is already sitting in, so rotating bought no containment and cost the invitee a dead link), `issue_invitation_login_grant()` (claim step: `auth.issue_login_grant` comm call with `create_if_missing`; wiring errors propagate — the view answers 503, never allow), `provision_member()` (org-created synthetic user, spec §C1: optional `billing.debit` → `auth.provision_user` with the org's `first_login_policies` **set** (#90, requires stapel-auth >= 0.17) → membership `accepted_at=now, provisioned=True` + `workspace.member_provisioned` emit; credentials letter only when an email anchor was passed), `suspend_member()` / `unsuspend_member()` (spec §C3: not removal — emits `workspace.member_suspended|unsuspended`, cache invalidation, mfa_suspension/mfa_restored letters for the `no_mfa` reason), `enforce_require_mfa()` (sync `auth.mfa_status` sweep, fail-open on auth-down), `lift_no_mfa_suspensions()`, `security_settings_for()` (typed `WorkspaceSecuritySettings` view of `Workspace.settings["security"]`), `reset_member_password()` (#110 — the ORG half of an administrative password reset: which policies, the `workspace.member_password_reset` emit, and telling the member. auth (`auth.admin_reset_password`, >= 0.18) owns the credential half — replace, revoke every live session, raise the first-login demands, write the actor onto its own audit row, refuse a staff/superuser target. The letter deliberately does NOT carry the new password: the admin who ordered the reset hands it over out of band, and a security alert that contains the credential is worth nothing as an alert), `apply_first_login_policies()` (#90 — `auth.apply_first_login_policies` on invitation acceptance; a NO-OP that makes no comm call at all when the org configured no policies, and fail-CLOSED when it did: an acceptance that cannot raise a demanded policy is refused and the whole transaction rolls back) |
| Permissions (`permissions.py`) | `role_at_least()` (rank-based, backward-compatible for the builtin four; `ROLE_HIERARCHY` kept as export), `get_membership()` (`.active()`; `include_suspended=True` widens to `.accepted()` for surfaces that must report the honest `membership_suspended` 403), `require_role()`, `has_capability()` / `require_capability()` (mandate model; suspended memberships never count), `has_active_mandate()` / `is_guest()` (mandate-model vardict 2026-08-03, org-program #85/#87 — the canonical guest predicate: "authenticated, no active mandate anywhere" is a STATE, not a role; workspace-agnostic on purpose, a member of workspace A is still a guest of workspace B) |
| Capabilities (`capabilities.py`, `conf.py`, `checks.py`) | Settings-registry mandate model: `BUILTIN_ROLES` (owner `*` 400 / admin 300 / member 200 / viewer 100), `effective_roles()` (last-wins `STAPEL_WORKSPACES["ROLES"]` overlay; `owner` system-protected), wildcard matcher (`*`, `prefix.*`), `capabilities_for()` / `role_has_capability()`, `role_exceeds_rank(role, actor_role)` (rank-gard, mandate-model vardict 2026-08-03: a role/rank ceiling — "may hand out at most your own rank" — enforced at invite/role-change/provision on top of the capability check; a capability alone only proves "may act at all", not "up to which rank", which stops being safe the moment a below-admin role also carries `members.invite`; unknown ranks on either side fail closed), `BUILTIN_CAPABILITY_LEVELS` + `capability_level()` (step-up levels; the three builtin `high` capabilities — `members.provision`, `members.password.reset`, `workspace.security.manage` — are enforced via `@requires_verification(scope="sensitive")`, and the full effective map is now also served over the wire by `GET roles` as `capability_levels`); system checks E001-E008 validate the overlays, `W007` reports a role ranked at or above `owner` |
| Entitlements (`entitlements.py`) | Billing seam: `check_org_entitlement()` / `check_entitlement()` → `billing.check_entitlement` comm Function with degrade-ALLOW when billing is absent (`FunctionNotRegistered` / `FunctionRouteNotConfigured`); enforcement on work-workspace creation (`workspaces.org`), invite/accept (`workspaces.members.max`, seats = `members.holds_seat()` (accepted, non-suspended) + `invitations.pending()` (live: not accepted/declined/revoked, TTL not elapsed) — a suspended membership stopped counting in 0.9.0, a **declined** invitation in 0.10.0; note the count deliberately reserves seats for invitees who have never signed in, which is where it parts ways with the owner's "active user" formula) and member provisioning (`workspaces.provision_user` bool + `debit_provision_credits()` — `billing.debit` with a deterministic `ws-provision:<uuid>` idempotency key when `PROVISION_USER_CREDITS` > 0) |
| HTTP API (`urls.py`, `views.py`) | Workspace list/create (list carries `is_guest` — the wire form of `permissions.is_guest`, computed off the same active-membership query, ANONYMOUS_ALLOWED so it stays the app header's live "which workspaces am I in" path for a guest too), detail (GET/PATCH/DELETE soft-delete), effective role registry (`GET roles` — now also carries `capability_levels`, the effective step-up map, so a frontend `RoleSelect` stops hardcoding its own copy), member list, invite, member role change / removal (last-owner protected; 0.37: a target that outranks the actor is refused with `error.403.role_exceeds_inviter_rank` on role change, removal, password reset and rename alike; emits `workspace.member_role_changed` / `workspace.member_removed`; invite / role-change / provision all three additionally enforce the rank-gard — `error.403.role_exceeds_inviter_rank`, mandate-model vardict 2026-08-03 — on top of the existing capability + owner-escalation checks), member provisioning (`POST <ws>/members/provision` — HIGH: step-up scope `sensitive` + capability `members.provision` + entitlement/debit; auth's structured errors pass through keyed), administrative password reset (`POST <ws>/members/<uid>/password/reset` — HIGH: step-up `sensitive` + capability `members.password.reset`; only an owner may reset an owner; the target set is *members this workspace provisioned* (`WorkspaceMember.provisioned`; an invited member brought an account of their own and is not resettable here), and everything outside it — unknown UUID, non-member, invited member, member of another workspace, the caller themselves — answers with ONE byte-identical 404; the first-login demands are the server's (`password_change` always, plus the workspace's `provisioned_user_policies`) — the request carries none, with the capability checked before any target row is read; auth's `error.403.privileged_account` for a staff target passes through keyed; auth unreachable is an honest 503, never a reported success), settings PATCH merges (0.37: top-level and `security` keys merge, a `null` removes a key, an unsent key is kept — `services.merge_settings_patch`), security-block PATCH (any PATCH whose RESULT changes `settings.security`, removal included, additionally gates on `workspace.security.manage` + step-up and triggers the require_mfa sweep), the admin-side invitation surface (#109: `GET <ws>/invitations` — `?status=pending|never_accepted|all` mapped onto the `InvitationQuerySet` predicates, `?search=` on the email, anchor-paginated on `created_at`, token never in the response; `POST <ws>/invitations/<id>/revoke`; `POST <ws>/invitations/<id>/resend` — 429 `error.429.invitation_resend_cooldown` with `retry_after` + a `Retry-After` header inside the cooldown window; all three gated on `members.invite`, invitation id scoped to the workspace so an unknown id and a foreign one answer identically; the invitation row carries `revoked_by_id` and `last_sent_at` so a screen can show who withdrew it and when it was last mailed), the roster's two name-edit PATCHes (0.19, absorbed from a client fleet: `PATCH <ws>/members/<uid>/name` writes stapel-profiles' `Profile.display_name` — the CANONICAL name, not `display_name_hint`, which goes dark once a profile exists — and `PATCH <ws>/invitations/<id>/name` writes the pending invitation's `display_name_hint`; both gated on `members.role.change` (NOT `members.invite`, deliberately: the hint IS the member's name after acceptance, so a registry that split them would let a role fix a name that reverts), both holding the value to stapel-profiles' `validate_display_name` and surfacing ITS `error.400.display_name_*` keys verbatim, with the 35-char ceiling as the serializer field's `max_length` (`error.400.field.max_length`) rather than a fifth, workspaces-minted key; only an owner may rename an owner; since 0.21 the write travels over comm, so it works wherever profiles is deployed, and a deployment with no provider and no route answers `error.503.profiles_not_configured` (`contact_support` — a configuration fact an operator resolves, distinct from the transient `error.503.profiles_unavailable`), never a 200 over a write that did not happen), the caller's own home workspace (`PUT`/`DELETE me/preferred-workspace` — user-scoped, not workspace-scoped: there is exactly one answer per person. Stored as `WorkspaceMember.is_preferred` with a partial unique constraint "at most one preferred membership per user", echoed on the list response as `preferred_workspace_id` under the same active-membership rule as `default_workspace_id`, and refusing unknown / non-member / pending / suspended targets with ONE identical 404. It is the "explicit choice" `DEFAULT_WORKSPACE_ID` already documents itself as yielding to; clients resolve preferred first, instance default second. Never `last_accessed_at` — that column is telemetry, and reading it as a choice is #239), invitation accept, the public invite-flow surface (`GET invitations/<token>` AllowAny preview with masked email / derived status / `email_registered`, `POST .../decline` authenticated + email-match, `POST .../claim` AllowAny login-grant mint for unregistered emails — throttled via `InvitationThrottle`, Django path-logging suppressed via `TokenPathNoLogMixin` so the URL-borne token never reaches logs), plus internal service-to-service endpoints (`IsServiceRequest \| IsStaffUser`): membership lookup and personal-workspace get-or-create |
| comm Functions (`functions.py`) | `workspaces.check_membership` (constant `CHECK_MEMBERSHIP`; response carries `capabilities` since 0.6) and `workspaces.check_capability` (constant `CHECK_CAPABILITY`), their batch forms `workspaces.check_memberships` / `workspaces.check_capabilities` and `workspaces.user_workspaces` (0.42), `workspaces.check_mandate`; registered idempotently in `AppConfig.ready()` with their schemas — see "Functions provided" |
| Events (`events.py`, `schemas/`) | `EVENT_WORKSPACE_PERSONAL_CREATED = "workspace.personal.created"`, `EVENT_WORKSPACE_MEMBER_REMOVED` / `EVENT_WORKSPACE_MEMBER_ROLE_CHANGED` (member lifecycle, spec §A4), `EVENT_WORKSPACE_MEMBER_PROVISIONED` / `EVENT_WORKSPACE_MEMBER_SUSPENDED` / `EVENT_WORKSPACE_MEMBER_UNSUSPENDED` (security harden, spec §C1/§C3), `EVENT_WORKSPACE_MEMBER_PASSWORD_RESET = "workspace.member_password_reset"` (#110 — the org-side audit record of an administrative reset, carrying the actor and the number of sessions it ended; auth writes its own `AuthAuditLog` row for the same act and the two are meant to agree; NO credential material), `EVENT_WORKSPACE_INVITATION_REVOKED = "workspace.invitation_revoked"` (#109 — tells the rest of the deployment who withdrew that invite; since 0.23 the row answers the same question itself via `revoked_by`, and the two are meant to agree — an event is a message, not a record you can query. The invited email is deliberately NOT in the payload), payload dataclasses, `EVENT_REGISTRY`; JSON Schemas in `schemas/emits/`, `schemas/consumes/`, `schemas/functions/` |
| `user.registered` subscriber (`actions.handle_user_registered`, in-process `@on_action`, on unless `LAND_ON_REGISTERED=False`) and its broker twin (`management/commands/consume_auth_events.py`, consumer group `workspaces-auth-events`) | Both call `services.land_registered_account()` → `resolve_landing_workspace(origin="street")`; `workspace.personal.created` is emitted once, by `ensure_personal_workspace`, only when it creates the workspace |
| GDPR (`gdpr.py`, `apps.py`) | `WorkspacesGDPRProvider` (section `"workspaces"`), registered with `stapel_core.gdpr.gdpr_registry` in `AppConfig.ready()`; export (memberships, owned workspaces, sent invites), delete (memberships removed, every sent invite that never became a membership deleted — `never_accepted()`, so declined/revoked/expired go too, not just live ones — owned workspaces **soft**-deleted), anonymize (`invited_by` cleared on accepted invites) |
| Errors (`errors.py`) | `WORKSPACES_ERRORS` keys (`error.404.workspace_not_found`, `error.403.forbidden_workspace`, `error.403.last_owner_cannot_be_removed`, `error.400.invitation_expired`, `error.403.missing_capability`, `error.402.entitlement_required`, `error.402.member_limit_reached`, `error.400.invitation_declined`, `error.409.email_already_registered`, `error.503.auth_unavailable`, `error.403.membership_suspended`, `error.400.invalid_provision_username`, `error.403.role_exceeds_inviter_rank` (rank-gard, 2026-08-03), `error.503.profiles_unavailable` (0.19), `error.503.profiles_not_configured` (0.21 — the comm route to profiles is not wired; `contact_support`, never `wait_and_retry`), ...) plus the four `error.400.display_name_{too_short,forbidden_chars,invisible_chars,emoji}` keys BORROWED verbatim from stapel-profiles (0.19 — same strings, same English, same remediation, re-declared only so this module's contract is honest about what its name-edit endpoints answer with; the rules behind them stay in that module alone), all registered via `register_service_errors`; `WorkspacesErrorKeysView` |
| Admin (`admin.py`) | `Workspace` / `WorkspaceMember` plain `ModelAdmin`s (business, undecorated); `WorkspaceInvitation` is `@access.secret` and subclasses `StapelModelAdmin` — see "Admin categories" below |
| Public API (`__init__.py`, PEP 562 lazy) | services + comm names + mandate-model helpers (`effective_roles`, `capabilities_for`, `role_has_capability`, `has_capability`, `require_capability`, `is_guest`, `has_active_mandate`, `resolve_landing_workspace`), entitlement seam (`check_org_entitlement`, `EntitlementResult`), event names, `WorkspacesGDPRProvider` — see `__init__.py` `_EXPORTS` |

Consumer-side helpers live in **stapel-core**, not here: `stapel_core.django.workspaces`
(`get_membership`, `require_role`, `invalidate_membership_cache`,
`get_or_create_personal_workspace` — HTTP against the internal API with a 30 s cache) and
`stapel_core.comm.call("workspaces.check_membership", ...)`. Other modules use those;
they never import `stapel_workspaces`.

## Extension points (fork-free)

### Settings

`conf.py` exposes the `STAPEL_WORKSPACES` namespace (`workspaces_settings`,
`stapel_core.conf.AppSettings`; resolution dict → env → default):

| Key | Kind | Default | What it customizes |
|---|---|---|---|
| `STAPEL_WORKSPACES["ROLES"]` | merge-registry (last-wins per role key) | `{}` | Product roles overlaid over `capabilities.BUILTIN_ROLES`; an entry replaces the builtin entry whole (`{"rank": int, "capabilities": [str]}`); `owner` is system-protected (checks E002); other roles rank below it (`W007`) |
| `STAPEL_WORKSPACES["CAPABILITY_LEVELS"]` | merge-registry | `{}` | Step-up levels (`"standard"`/`"high"`) overlaid over `BUILTIN_CAPABILITY_LEVELS`; the builtin `high` pair is enforced by `@requires_verification(scope="sensitive")` on provision + security PATCH |
| `STAPEL_WORKSPACES["INVITATION_TTL_DAYS"]` | tuning | `7` | Invitation link lifetime (`services.create_invitation`) |
| `STAPEL_WORKSPACES["INVITATION_THROTTLE"]` | tuning | `"30/min"` | DRF `ScopedRateThrottle` rate (scope `workspace-invitation`) for the AllowAny invite endpoints (preview + claim) — enumeration backstop; `None` disables |
| `STAPEL_WORKSPACES["INVITATION_RESEND_COOLDOWN_SECONDS"]` | tuning | `600` | Seconds before an invited address may be mailed about its invitation again (`POST <ws>/invitations/<id>/resend` → 429). A duration, not a DRF rate, because the window belongs to the recipient's inbox and not to the calling admin; `0`/`None` disables, a malformed value is `stapel_workspaces.E009` at `manage.py check` |
| `STAPEL_WORKSPACES["INVITATION_ROTATE_TOKEN_ON_RESEND"]` | behaviour | `False` | Whether a resend mints a new token and kills the link already in the invitee's mailbox. Off since 0.23 (it was unconditional before): the resend goes to the same address, so rotation narrows nothing and turns the letter the invitee is most likely to click into a 404. Revoke + re-invite is the answer when a token is believed leaked |
| `STAPEL_WORKSPACES["PROVISION_USER_CREDITS"]` | tuning | `0` | Credits debited per provisioned org user via `billing.debit` (`0` = free; degrade-allow without billing) |
| `STAPEL_WORKSPACES["STREET_LANDING_MODE"]` | axis (`"personal"` \| `"none"`) | `"personal"` | Read by `services.resolve_landing_workspace(user, origin=...)` for every un-invited (`"street"`/`"anon"`) origin (org-program #85, mandate-model vardict 2026-08-03): `"personal"` (default, back-compat) mints/get-or-creates a Personal workspace and makes the user its OWNER — the pre-#85 behavior, unchanged for any deployment that never touches this key; `"none"` creates no workspace at all, so the account is a guest (`permissions.is_guest`) until an existing organization invites it. Never consulted for `origin="invited"` — an accepted invitation grants a mandate through `accept_invitation` regardless of this setting. |
| `STAPEL_WORKSPACES["LAND_ON_REGISTERED"]` | bool | `True` | 0.37: subscribe `user.registered` in-process and apply the street landing policy to every new account (the in-process twin of `consume_auth_events`; on the in-process bus nothing runs that command). Turn off when the project subscribes `user.registered` itself, e.g. to pass `origin="invited"`. |
| `STAPEL_WORKSPACES["ENSURE_LANDING_ON_LIST"]` | bool | `False` | 0.36: `GET /` first applies `resolve_landing_workspace(user, origin="street")` for a caller with no membership row in any state, so a fresh account's first list is not empty while the asynchronous `user.registered` subscriber is still on its way. Shares the subscriber's serialised, idempotent primitive. Leave off where some registrations must not get a personal workspace (an in-process subscriber passing `origin="invited"`). Skipped for a request under a delegated (read-only) token (0.42). |
| `STAPEL_WORKSPACES["AUDIT_SINK"]` | seam (dotted path, `no_env`) | `stapel_workspaces.audit.eventstore_sink` | Where every membership-journal line goes — `callable(stream, payload, *, project, container)`, the SAME contract as `STAPEL_GATEWAY["AUDIT_SINK"]`, so one custom sink (SIEM shipper, syslog) serves both seams. The default appends to `stapel_core.eventstore` and flushes (membership transitions are read back by admin UIs immediately; the per-process write buffer would otherwise hide a line from a sibling worker). A deployment that swaps the sink away from the event store takes over serving history too — `GET <id>/audit` reads the store only |
| `STAPEL_WORKSPACES["STORAGE_USAGE_FUNCTION"]` | comm Function name | `"docs.usage"` | 0.38: the storage owner's absolute figure (`{"bytes_total": int}`) that `manage.py reconcile_storage_usage [--workspace ID] [--dry-run]` sets `storage_used_bytes` to — the repair for bytes stored before the consumer existed or a parked delta. Called with `caller_service` = this service, so the owner must trust it (stapel-docs: `INTERNAL_TRUSTED_SERVICES`). Run once on adoption, then on a schedule; `""` disables |
| `STAPEL_WORKSPACES["STORAGE_DELTA_RECEIPT_DAYS"]` | int | `30` | 0.38: how long an applied storage `event_id` is remembered for redelivery dedupe; `reconcile_storage_usage` prunes older receipts |
| `STAPEL_WORKSPACES["INVITATION_ACCEPT_HOOK"]` | seam (dotted path or callable, `no_env`) | `None` | 0.41: `hook(*, invitation, member, user, created) -> None`, run INSIDE `accept_invitation`'s transaction after the membership row exists; `invitation.payload` is the inviter's opaque data, `created=False` for an existing member. Raise `hooks.HookRefused(error_key, status=, params=)` to answer with the host's own error, anything else to fail — the acceptance rolls back either way. `stapel_workspaces.E012` at boot when it does not import / is not callable |
| `STAPEL_WORKSPACES["JOIN_REQUEST_VALIDATOR"]` | seam (dotted path or callable, `no_env`) | `None` | 0.41: `validator(*, workspace, user, payload) -> dict | None` before a join request is written; returns the payload to store (`None` keeps it), `HookRefused` answers the requester with the host's key. Unset: any JSON object within `PAYLOAD_MAX_BYTES` is stored as sent |
| `STAPEL_WORKSPACES["JOIN_REQUEST_APPROVE_HOOK"]` | seam (dotted path or callable, `no_env`) | `None` | 0.41: `hook(*, join_request, member, actor, created) -> None`, INSIDE `approve_join_request`'s transaction; same refusal/rollback contract as the accept hook |
| `STAPEL_WORKSPACES["PAYLOAD_MAX_BYTES"]` | tuning | `4096` | 0.41: ceiling on the serialized invitation / join-request payload (`error.400.payload_too_large`) |
| `STAPEL_WORKSPACES["JOIN_CODE_LENGTH"]` | tuning | `8` | 0.41: length of a minted join code (clamped 6..32; alphabet without 0/O/1/I/L) |
| `STAPEL_WORKSPACES["JOIN_CODE_THROTTLE"]` | tuning | `"10/min"` | 0.41: per-account DRF rate (scope `workspace-join-code`) on `GET join-codes/<code>` and `POST join-requests` — the enumeration backstop for a hand-typed code; `None` disables |
| `STAPEL_WORKSPACES["JOIN_REQUEST_DEFAULT_ROLE"]` | axis | `"member"` | 0.41: role an approval grants when the approver names none |
| `STAPEL_WORKSPACES["WORKSPACES_INVITATIONS"]` | route axis (bool, `no_env`) | `True` | 0.43: mounts the email-invitation block (invite, admin invitation list/revoke/name/resend, token accept/preview/decline/claim). See "Route axes" below |
| `STAPEL_WORKSPACES["WORKSPACES_PHONE_INVITATIONS"]` | route axis (bool, `no_env`) | `False` | 0.43: the `phones` field of `POST <ws>/members/invite`; off = field absent, `phones` refused with `error.400.phone_invitations_disabled`, no phone invitation created, resent or texted, `W003` silent. Needs `WORKSPACES_INVITATIONS` (`E013`) |
| `STAPEL_WORKSPACES["WORKSPACES_MY_INVITATIONS"]` | route axis (bool, `no_env`) | `False` | 0.43: mounts `me/invitations` + `me/invitations/<id>/accept`. Needs `WORKSPACES_INVITATIONS` (`E013`) |
| `STAPEL_WORKSPACES["WORKSPACES_JOIN_CODES"]` | route axis (bool, `no_env`) | `False` | 0.43: mounts join codes + join requests; off = a stored `join_code` admits nobody. A join-request hook configured while off is `E014` |
| `STAPEL_WORKSPACES["WORKSPACES_PROVISIONING"]` | route axis (bool, `no_env`) | `True` | 0.43: mounts `members/provision` + the administrative password reset; a provisioning knob set while off is `W004` |
| `STAPEL_WORKSPACES["WORKSPACES_INTERNAL_API"]` | route axis (bool, `no_env`) | `True` | 0.43: mounts `internal/...`; core's workspaces client and its preflight probe call them in a split deployment — leave on unless nothing calls them |
| `STAPEL_WORKSPACES["AUDIT_STREAM"]` | axis | `"workspace.audit"` | The event-store stream the journal is written to and read from (one stream per journal; the workspace is the `workspace_id` payload filter). Retention/rollups/backends key on this name via `STAPEL_EVENTSTORE` (`RETENTION`, `ROUTES`); `manage.py audit_trail` discovers it by the `*.audit` convention |
| `FRONTEND_URL` | flat Django setting | `""` | Base URL for the frontend links in letters: `/invite/{token}` (invite), `/login` (provisioned account), `/settings/security` (mfa_suspension), `/workspaces/{slug}` (mfa_restored) |
| `STAPEL_COMM` / `STAPEL_BUS_BACKEND` | core namespaces (`stapel_core.comm.config`, `stapel_core.bus`) | — | Transport for all emits/consumes/function calls (in-process in a monolith, bus in microservices) — deployment config, not code |
| `WORKSPACES_SERVICE_URL`, `SERVICE_API_KEY` | env vars (consumer side, in `stapel_core.django.workspaces`) | `http://stapel-workspaces:8000`, `""` | Where other services reach the internal membership API, and the `X-API-KEY` they present |

**Not configurable today** (hard-coded; making any of them a setting is an upstream
contribution): default storage quota (5 GiB, `Workspace.storage_limit_bytes`), slug
auto-generation (`services._make_unique_slug`), the 30 s consumer-side membership
cache TTL (`stapel_core.django.workspaces.CACHE_TTL_SECONDS`).

### Swappable models

None. `Workspace`, `WorkspaceMember`, `WorkspaceInvitation`, `JoinRequest`,
`WorkspaceMemberRemoval` are not swappable and have
fixed `db_table` names (`workspaces_*`). The user binding follows standard Django: the
FKs (`Workspace.owner`, `WorkspaceMember.user`/`invited_by`,
`WorkspaceInvitation.invited_by`) target `settings.AUTH_USER_MODEL`, and runtime code
resolves the user via `django.contrib.auth.get_user_model()` — never the concrete
`stapel_core.django.users.models.User`. Host projects extend the user by subclassing
`AbstractStapelUser` and pointing `AUTH_USER_MODEL` at it (see
`stapel_core.django.users.models`).

To attach extra per-workspace data without a fork:

- `Workspace.settings` — a JSON bag, PATCHable through the workspace API
  (`WorkspaceUpdateRequest.settings`; keys merge, `null` removes one); the sanctioned
  place for app-level workspace preferences.
- An app-layer side table with a FK/OneToOne to `workspaces_workspace` /
  `workspaces_member`.

New columns, indexes, or constraints on these tables = upstream contribution
(migrations live in this repo).

**Upgrade order.** Run `migrate` before rolling the processes: the schema of a
release accepts writes from the release before it. A NOT NULL column added to
an existing table therefore carries `db_default` as well as `default`, since
the previous release's INSERT does not name it
(`tests/test_n1_insert_safety.py` fails otherwise). 0.41.0–0.43.0 shipped
`workspaces_invitation.phone`/`payload` without it; `0015` adds the database
defaults, so hosts on those releases apply it before rolling.

### Roles / permissions customization

Since 0.6 the role set is a **settings-registry** (org-program spec §A1):
`capabilities.BUILTIN_ROLES` ships the four builtin roles (owner rank 400 `*`,
admin 300, member 200, viewer 100) and a host project adds or overrides roles via
`STAPEL_WORKSPACES["ROLES"]` (last-wins per key, entry replaces whole; capability
strings are namespaced `"<domain>.<action>"`, wildcards `"*"` / `"prefix.*"`).
`owner` cannot be overridden or removed (system check E002 + runtime backstop);
per-workspace custom roles are deliberately NOT supported (roles are product-level;
the `effective_roles()` seam allows a future per-workspace overlay without API
breakage). Product roles rank below `owner`; the system check
`stapel_workspaces.W007` (Warning) reports each role ranked at or above it.
`models.Role` (TextChoices) stays as the builtin enum; serializers
validate against the effective registry (the stapel-recordings `SourceType`
precedent). The `GET /workspaces/api/v1/roles` endpoint and `my_capabilities` on
workspace responses surface the registry to frontends.

What **is** app-layer:

- Capability checks in your own code via `stapel_workspaces.permissions.has_capability`
  / `require_capability` (in-service), `stapel_core.django.workspaces.require_capability`
  or `comm.call("workspaces.check_capability")` (from any other service, no import of
  this app); role-threshold checks (`role_at_least` / `require_role`) remain for
  rank-ordered decisions.
- Enforced invariants you can rely on (and must not re-implement loosely): only owners
  may grant/revoke the OWNER role; the last owner cannot be demoted or removed
  (`error.403.last_owner_cannot_be_removed`); only *accepted* memberships count for
  access checks and for `check_membership`.

### `is_self` on a member row

Every `MemberResponse` carries `is_self` — whether that row IS the caller —
derived on the server. It is not a convenience: the client cannot answer it
reliably (a roster payload is the same bytes for every viewer, and comparing
`user_id` against an id the client believes is its own is inference, not
knowledge), and two endpoints refuse actions on the caller's own row in ways a
UI must not walk into. `DELETE .../members/{user_id}` on yourself is leaving,
not removing; `POST .../members/{user_id}/password-reset` refuses your own row
with the same `member_not_found` 404 a stranger gets, which a roster without
`is_self` will render as "this member has been removed".

`_member_to_dto` takes `viewer_id` keyword-only and **without a default**, so a
new call site cannot silently answer "not you" for the viewer's own row. The
service-to-service read (`InternalMembershipView`) passes `None` explicitly —
its caller is a service, not a member — and the field is `false` there.

### Serializer seams (`views.py`)

`SerializerSeamsMixin` is an alias for the canonical
`stapel_core.django.api.views.SerializerSeamMixin` (core >= 0.45.0) — this module
no longer keeps a copy of it. Every public view mixes it in with class attributes
`request_serializer_class` / `response_serializer_class` and overridable getters
`get_request_serializer_class()` / `get_response_serializer_class()`
(`WorkspaceListCreateView` adds `list_response_serializer_class` +
`get_list_response_serializer_class()`). To change a payload shape: subclass the view,
swap the class attribute (serializers are `StapelDataclassSerializer`s over the
dataclasses in `dto.py` — pair a new serializer with a new dataclass), and mount your
subclass in the host URLconf instead of the stock route. HTTP method bodies stay
untouched.

| View | Route (name) | Request serializer | Response serializer |
|---|---|---|---|
| `WorkspaceListCreateView` | `""` — mount root (`workspace-list`) | `WorkspaceCreateRequestSerializer` | `WorkspaceResponseSerializer`; list: `WorkspaceListResponseSerializer` |
| `WorkspaceDetailView` | `<uuid:workspace_id>` (`workspace-detail`) | `WorkspaceUpdateRequestSerializer` | `WorkspaceResponseSerializer` |
| `MemberListView` | `<ws>/members` (`workspace-members`) | — | `MemberResponseSerializer` (anchor-paginated: `?search=`, `anchor`/`limit`/`direction`) |
| `MemberInviteView` | `<ws>/members/invite` (`workspace-member-invite`) | `MemberInviteRequestSerializer` | `MemberInviteResponseSerializer` |
| `MemberDetailView` | `<ws>/members/<user_id>` (`workspace-member-detail`) | `MemberUpdateRequestSerializer` | `MemberResponseSerializer` |
| `InvitationAcceptView` | `invitations/accept` (`workspace-invitation-accept`) | `InvitationAcceptRequestSerializer` | `MemberResponseSerializer` |
| `InternalMembershipView` | `internal/<ws>/members/<user_id>` (`workspace-internal-membership`) | — | `InternalMembershipResponseSerializer` (`MemberResponse` + `connectors_allowed`, 0.42) |
| `InternalPersonalWorkspaceView` | `internal/users/<user_id>/personal` (`workspace-internal-personal`) | — | — (plain dict; no seam mixin) |

### Scope providers for other modules (`scope.py`)

Chat, tasks, video and posts ship a single-scope `ScopeProvider` and refuse
to boot beside workspaces with it (`stapel_chat.E005`, `stapel_tasks.E007`,
`stapel_video.E009`). The host writes the swap; this module answers its
questions so the swap holds no membership rules of its own:

- `active_workspace_id(request)`: the `X-Workspace-Id` header when the caller
  is an active member there (a foreign or malformed header is `""`, never a
  fall back); else the preferred workspace; else `DEFAULT_WORKSPACE_ID` when
  the caller is in it; else the only active workspace; else `""`.
  Remembered per request.
- `is_member(user, workspace_id)`, `grants(user, workspace_id, capability)`:
  by user, for sockets and Functions. Both go through `get_membership`, so
  suspension, soft deletion and the MFA door hold.
- `WorkspaceScope`: a mixin with `workspace_of`, `member_of`, `grants`,
  `only_workspace(queryset, request, field=None)` (empty without a scope).
  `stapel-create-project` emits the providers built on it.
- Batch forms (0.42), for fan-out: `members_among(user_ids, workspace_id)`
  and `holders_among(user_ids, workspace_id, capability)` (module functions
  and mixin methods; ids come back as given — every spelling of one user,
  so `"ab…"`, `"AB…"` and a `UUID` each get the single path's answer), and
  `WorkspaceScope.members_holding(scope_key, capability, limit)` (stapel-posts'
  method name and shape). Underneath, `permissions.members_of(workspace_id,
  user_ids)`, `permissions.holders_of(workspace_id, capability, user_ids)`,
  `permissions.members_holding(workspace_id, capability, limit)` apply
  `get_membership`'s rules row for row (active, live workspace, the MFA
  door, the effective role registry with host overlays) in one query
  however many ids. The one exception is the MFA door itself: a member of a
  `require_mfa` workspace whose factor was never confirmed is asked about
  (`auth.mfa_status`, the answer stored), as the single path asks — except
  that once auth cannot be reached the rest of that batch is not asked and
  stays out (what asking would have answered), so one batch costs at most
  one failed call during an auth outage.
  A chat provider maps `scope_members` → `members_among` and
  `capability_holders` → `holders_among`.

### Route axes and `GET v1/capabilities` (0.43)

`include("stapel_workspaces.urls")` mounts what the configuration enables.
Each block is a factory in `urls_v1.py` (`get_<block>_urls(enabled=None)`,
re-exported from `urls.py`; `enabled=True/False` overrides the flags for a
host assembling its own URLconf) gated through core's
`stapel_core.django.surface.gated_urls("workspaces.<block>", …)`, recorded in
the local `GATE_REGISTRY` and core's `SURFACE_REGISTRY` (a block forced on
against its flags is `stapel_core.surface.W001`). A block forced
on with `enabled=True` while its axis is off works by its own rules (core
warns `W001`): service-level gates exist only for phone invitations, join
codes and `me/access` (below), so a forced join-code block finds no code
while a forced `me/invitations` block lists and accepts. The
`GET v1/capabilities` key still follows the axis. Turn the axis on instead. An axis that is off: the
routes 404 and are absent from the runtime OpenAPI schema. The bool axes are
settings only (`no_env`): the host reads its own environment and passes the
values in `STAPEL_WORKSPACES`. The membership-entry axes (phone invitations,
my invitations, join codes) are off by default, the rest on. The published `docs/schema.json` is emitted with every axis
on (`_codegen_settings.FULL_SURFACE`).

| Route (under `v1/`) | Block | Axis | Default |
|---|---|---|---|
| `capabilities` | `capabilities` | always on: the frontend asks which surfaces exist before rendering any | on |
| `""` (list/create), `roles`, `instance`, `me/preferred-workspace`, `<ws>` | `workspaces` | always on: the module itself (creation is decided by `WORKSPACE_CREATE_POLICY` in the view, 403) | on |
| `<ws>/members`, `<ws>/members/<uid>`, `<ws>/members/<uid>/name` | `members` | always on: the roster and its management | on |
| `<ws>/audit` | `audit` | always on: the membership history | on |
| `error-keys/` | `error_keys` | always on: translation collector, out of the product contract | on |
| `<ws>/members/invite`, `<ws>/invitations`, `<ws>/invitations/<id>/revoke`, `<ws>/invitations/<id>/name`, `<ws>/invitations/<id>/resend`, `invitations/accept`, `invitations/<token>`, `invitations/<token>/decline`, `invitations/<token>/claim` | `invitations` | `WORKSPACES_INVITATIONS` | on |
| (field `phones` of `<ws>/members/invite`) | — | `WORKSPACES_PHONE_INVITATIONS` | off |
| `me/invitations`, `me/invitations/<id>/accept` | `my_invitations` | `WORKSPACES_MY_INVITATIONS` | off |
| `me/join-requests`, `me/join-requests/<id>`, `me/join-requests/<id>/cancel`, `join-codes/<code>`, `join-requests`, `<ws>/join-code` (GET/DELETE), `<ws>/join-code/rotate`, `<ws>/join-requests`, `<ws>/join-requests/<id>/approve`, `<ws>/join-requests/<id>/decline` | `join_codes` | `WORKSPACES_JOIN_CODES` | off |
| `me/access` | `access` | ANY of `WORKSPACES_PHONE_INVITATIONS`, `WORKSPACES_MY_INVITATIONS`, `WORKSPACES_JOIN_CODES` (`ACCESS_STATE_FLAGS`) | off |
| `<ws>/members/provision`, `<ws>/members/<uid>/password/reset` | `provisioning` | `WORKSPACES_PROVISIONING` | on |
| `internal/<ws>/members/<uid>`, `internal/users/<uid>/personal` | `internal_api` | `WORKSPACES_INTERNAL_API` | on |

Behind the routes, the off state holds where a host calls the services:
`create_invitation` / `invite_members` / `resend_invitation` raise
`services.PhoneInvitationsDisabled` for a phone anchor and no SMS is
requested; `workspace_by_join_code` (every consumer of a code reads it) is
`None`; with phone invitations off the invite request has no `phones`
field (sent anyway: `{"phones": ["error.400.phone_invitations_disabled"]}`)
and `emails` is required, answered as an email-only endpoint answers
(`{"emails": ["This field is required."]}`, `{"emails": ["At least one email
is required"]}`); a phone invitation is not accepted by id
(`me/invitations/<id>/accept` 404); `me/access` reports `invited` by email only with my invitations on,
by phone only with phone invitations on, and `pending` only with join codes
on (`member`, `suspended`, `revoked` always). `invitations_addressed_to` looks
at phone anchors only while phone invitations are on. An invitation that is
already out keeps working through its token link. Rows an off axis leaves
unused (a stored join code, pending join requests, live phone invitations)
are kept; `migrate` and `check --database default` report them
(`stapel_workspaces.W006`), and a join-code knob the host set while join
codes are off is `W005`. The builtin roles keep
`members.join_code.manage` and `members.requests.decide` in `GET roles`
whatever the axis says — harmless, nothing acts on them while the block is
off.

**`GET v1/capabilities`** — `WorkspacesCapabilitiesView`, `AllowAny`, no
authentication classes, built by `services.surface_capabilities()` from the
same flag tuples the URLconf gates with (`urls_v1.INVITATIONS_FLAGS`,
`PHONE_INVITATIONS_FLAGS`, `MY_INVITATIONS_FLAGS`, `JOIN_CODES_FLAGS`,
`ACCESS_STATE_FLAGS`, `PROVISIONING_FLAGS`, `INTERNAL_API_FLAGS`). Every key
is always present:

```json
{"invitations": {"email": true, "phone": false, "mine": false},
 "join_codes": false, "access_state": false, "provisioning": true,
 "internal_api": true, "create_policy": "open"}
```

`invitations.phone` is true only while the invite route that carries the
field is mounted too. `create_policy` is the effective
`WORKSPACE_CREATE_POLICY` (`open` / `instance_owner` / `closed`) — a policy,
not an axis.

Boot checks: `stapel_workspaces.E013` (phone or my invitations on, invitations
off), `E014` (`JOIN_REQUEST_VALIDATOR` or `JOIN_REQUEST_APPROVE_HOOK`
configured while `WORKSPACES_JOIN_CODES` is off — names both settings),
`W004` (`PROVISION_USER_CREDITS > 0` or `PROVISION_EMAIL_INITIAL_PASSWORD`
while provisioning is off). `W003` runs only with phone invitations on.

### Membership entry (0.41): phone invitations, join codes, join requests

Three ways in, one transaction each, and the host's half of the fact rides
inside it:

- **Phone invitation.** An invitation's anchor is exactly one of `email` /
  `phone` (DB check `workspaces_invitation_one_anchor`; one live invitation
  per (workspace, phone) like per email). `phone` is E.164, normalised as
  stapel-auth normalises the phone it verifies (`phones.normalize_phone`).
  Delivery: `request_notification("workspace.invitation.phone", phone=…,
  variables={workspace_name, inviter_name, accept_url})` — the SMS channel
  is stapel-notifications'; this module never calls a provider. The type
  is built into stapel-notifications >= 0.32.0 (SMS to the raw number,
  transactional, a per-number send budget; the link is never journalled);
  a `user_id` rides along only when an account verified that number, and a
  user model without a phone column just sends to the number. Acceptance: the account whose **verified** phone
  (`User.phone` + `is_phone_verified`, written by auth's phone OTP) equals
  the anchor — `services.invitation_addressed_to` is the one rule, used by
  the token accept, decline and the by-id accept. There is no claim step:
  `auth.issue_login_grant` is email-bound, and signing in by phone OTP
  already creates/proves the account.
- **Join code → join request.** `Workspace.join_code` (NULL = off) is
  minted by `rotate_join_code`; the lookup reveals only id, name and the
  caller's own access state. `submit_join_request` runs
  `JOIN_REQUEST_VALIDATOR`, and the DB allows one `pending` request per
  (workspace, user) (`workspaces_join_request_one_pending`); a lost insert
  race is answered from the winner's row. `approve_join_request` takes the
  workspace lock, re-reads the request as pending (a second approval or one
  racing a withdrawal raises `JoinRequestNotPending`), counts the seat,
  creates the membership, applies first-login policies and runs
  `JOIN_REQUEST_APPROVE_HOOK` — all or nothing. An existing member cannot
  file one (`error.400.already_workspace_member`).
- **Access state.** `services.access_states(user, workspace_id=None)` —
  `member > suspended > invited > pending > revoked`, per workspace;
  `GET me/access` is its wire form. `revoked` is read from
  `WorkspaceMemberRemoval`, written by `remove_member` when the actor is not
  the member. It lives here because every input is this module's own rows
  (membership, invitation, request, removal); a host's finer reason (a
  domain link ended) stays in the host.
- **The library's doors re-check the actor's mandate under the lock
  (0.42.1).** A door checks "may YOU" before the service takes
  `lock_workspace`; a removal, demotion or suspension of the actor that
  commits in between used to let the write through. The services take an
  opt-in `reverify_actor=True` (default `False`): `invite_members`,
  `revoke_invitation`, `change_member_role`, `remove_member`,
  `approve_join_request`, `decline_join_request`, `rotate_join_code`,
  `disable_join_code`, `delete_workspace`, `provision_member` (the saga's
  membership step) and `reset_member_password` (the auth call is made under
  the lock). `resend_invitation(actor=)` re-checks when an actor is given.
  With it, the actor's membership is re-read (no row lock: the workspace
  lock orders it, and locking a second member row deadlocks against bulk
  member updates) after `lock_workspace` — admitted (accepted, not suspended, live workspace),
  the `require_mfa` policy as a pure read (never asking auth, never
  suspending inside a transaction that may roll back), the operation's
  capability, the owner-only gate, the rank ceiling for roles handed out
  and acted on — and a lost mandate raises `services.ActorMandateLost`
  (`error_key` + `params` = the door's own 403). `actor=None` is a system
  write; a member removing their own row (leaving) needs no mandate. Every
  view of this module passes it; the view-side writes (workspace PATCH incl.
  the security block, member and invitation name edits) take the lock and
  re-check themselves. The PATCH merges onto the locked row, so a join code
  or security block changed while it waited is kept; switching
  `require_mfa` off records the audit line and lifts the `no_mfa`
  suspensions in the same transaction. Reset-password and the member name
  edit hold the workspace lock across their comm call (auth, profiles): a
  slow peer holds up that workspace's membership writes for the call's
  duration.
- **Bulk member writes take the workspace lock.** `lift_no_mfa_suspensions`
  runs under `lock_workspace`; an account erasure (`erasure.erase_account`,
  `delete_account_rows`), a workspace erasure and a `user.merged` transfer
  lock every affected workspace first through `services.lock_workspaces`
  (ascending id order). A host that bulk-updates member rows should do the
  same, or it can deadlock against a membership write that holds the
  workspace lock and a member row. The one write that still skips it is a
  single-row suspension (MFA lost, account deactivated); one committed after
  a door's re-read is ordered after that write.
- **Host doors keep their own authority, and their own check.** The
  default (`reverify_actor=False`) behaves exactly as 0.42.0: a host door
  that calls these services on a domain rule of its own (a resident who
  may invite their household without `members.invite`) is not re-checked
  by the library, because the library cannot know that rule. Such a door
  MUST re-check its own rule inside the same transaction, after
  `lock_workspace` (or a host lock that takes it first), before calling
  the service — otherwise the same race is open in the host.
- **Not re-checked under the lock** (the door's check only): reads, the
  invitee's own transitions (accept, decline an invitation, cancel a join
  request, which need no mandate), and the `enforce_require_mfa` sweep that
  runs after the PATCH commits (it asks auth about every member).

Payloads (`WorkspaceInvitation.payload`, `JoinRequest.payload`) are opaque
JSON objects (`PAYLOAD_MAX_BYTES`), shown to the workspace's deciders and to
the invitee/requester — never secrets. Events carry ids only.

### Events & functions (comm surface)

Transport-agnostic via `stapel_core.comm` (`emit` uses the transactional outbox: an
event leaves iff the surrounding DB transaction commits). JSON Schemas in `schemas/`.

**Emits** (from `services.py`):

| Event | Payload (required) | When |
|---|---|---|
| `workspace.created` | `workspace_id`, `owner_id`, `name`, `type` | Every workspace creation (owner membership seeded in the same transaction) |
| `workspace.member_joined` | `workspace_id`, `user_id`, `role` | Invitation accepted; owner seeded at personal-workspace bootstrap. Re-emitted for already-existing memberships — subscribers must be idempotent |
| `workspace.personal.created` | `workspace_id`, `user_id` | Personal workspace auto-created (constant `EVENT_WORKSPACE_PERSONAL_CREATED`; payload dataclass `WorkspacePersonalCreatedPayload`) |
| `workspace.member_provisioned` | `workspace_id`, `user_id`, `role`, `provisioned_by` | Org-created (synthetic) member joined via `POST members/provision` — audit/metering; never carries credentials |
| `workspace.member_suspended` | `workspace_id`, `user_id`, `role`, `reason` | Membership suspended (spec §C3; canonical reason `no_mfa`) — subscribers revoke live access like on `member_removed` |
| `workspace.member_unsuspended` | `workspace_id`, `user_id`, `role`, `reason` | Suspension lifted (member enabled MFA, or the org dropped `require_mfa`) |
| `workspace.join_request_submitted` / `_cancelled` | `workspace_id`, `join_request_id`, `user_id` | 0.41: a join request was filed / withdrawn by its requester |
| `workspace.join_request_declined` | `workspace_id`, `join_request_id`, `user_id`, `decided_by` | 0.41: an admin declined (the reason stays on the row) |
| `workspace.join_request_approved` | `workspace_id`, `join_request_id`, `user_id`, `role`, `decided_by`, `member_created` | 0.41: approved; the membership and the approve hook committed with it. `workspace.member_joined` is emitted too when `member_created` |
| `workspace.deleted` | `workspace_id`, `owner_id`, `deleted_by`, `type`, `member_count` | `delete_workspace` — the terminal `deleted_at`, announced in the same transaction so every module that keys data by workspace id learns while the id still resolves |
| `gdpr.section.erased` | `correlation_id`, `owner`, `subject_type`, `subject_key`, `counts` | This module's erasure receipt — see **Erasure** below |
| `gdpr.owner.alive` | `owner`, `subject_types` | Answer to `gdpr.owner.probe` — see **Erasure** below |

**Consumes** (`actions.py`, `@on_action`; handlers must be idempotent — delivery is
at-least-once):

| Event | Handler | Effect |
|---|---|---|
| `gdpr.erasure.requested` | `stapel_core.gdpr.register_gdpr_owner`, called from `apps.ready()` over `erasure.erase_subject` | Erase the named subject (`account` or `workspace`) and receipt with counts — see **Erasure** below |
| `gdpr.owner.probe` | Same registration | Answer `gdpr.owner.alive` **from the subscriber that erases** — see **Erasure** below |
| `user.deleted` | Same registration (`legacy_user_deleted`) | Deprecated upstream (gdpr removes it in 0.6.0). Same `erase_account` as the erasure path, and it receipts too when the payload carries a `correlation_id` |
| `user.mfa_disabled` | `handle_user_mfa_disabled` | Suspend the user's memberships (reason `no_mfa`) in every workspace whose `settings.security.require_mfa` is on |
| `user.mfa_enabled` | `handle_user_mfa_enabled` | Lift the user's `no_mfa` suspensions (only that reason) |
| `user.deactivated` | `handle_user_deactivated` | The ACCOUNT was administratively deactivated in auth (#92) — suspend **every** accepted membership (reason `account_deactivated`), whatever the workspace's policy says. Reversible; no row deleted; the seat is freed |
| `user.reactivated` | `handle_user_reactivated` | Lift the `account_deactivated` suspensions only — a `no_mfa` suspension belongs to the MFA consumer and stays |
| `document.storage_changed` | `handle_document_storage_changed` → `storage_usage.apply_storage_delta` | 0.38: move `Workspace.storage_used_bytes` by the signed `delta_bytes`, exactly once per envelope `event_id` (`StorageDeltaReceipt`, unique, committed with the `F()` update). Unusable payload → logged and dropped; unknown workspace → nothing counted. No schema is shipped here: the fact and its schema belong to the emitter |

`user.deactivated` and `user.deleted` are deliberately **different paths**:
deactivation is administrative and reversible and must leave a *suspended*
membership to come back to; GDPR deletion removes the rows. See
`models.MemberState` for the full `invited`/`active`/`suspended`/`deleted`
vocabulary.

(`schemas/consumes/user.deletion_initiated.json` is declared, but `actions.py` currently
subscribes only to `user.deleted`.)

`user.registered` is subscribed in-process (`actions.handle_user_registered`, off with
`LAND_ON_REGISTERED=False`); the `consume_auth_events` management command is the broker
twin. Both run one idempotent body, so a deployment running both makes one workspace.

**Functions provided:**

| Function | Payload | Returns | Notes |
|---|---|---|---|
| `workspaces.check_membership` (`CHECK_MEMBERSHIP`) | `{"workspace_id": uuid-str, "user_id": uuid-str}` | `{"is_member": bool, "role": str \| null, "capabilities": [str], "connectors_allowed": bool}` | Only *accepted*, *non-suspended* memberships count. Mirrors the internal HTTP endpoint (`InternalMembershipView`). Call via `stapel_core.comm.call` — never import this app |
| `workspaces.check_capability` (`CHECK_CAPABILITY`) | `{"workspace_id", "user_id", "capability"}` | `{"allowed": bool, "role": str \| null, "connectors_allowed": bool}` | `role` is reported for a member who lacks the capability |
| `workspaces.check_memberships` (`CHECK_MEMBERSHIPS`, 0.42) | `{"workspace_id", "user_ids": [uuid-str] (<= 1000)}` | `{"workspace_id", "connectors_allowed", "results": [{"user_id", ...check_membership answer}]}` | Batch form, one result per distinct id in the order given, a constant number of queries; more than 1000 ids is refused by the provider itself, schema validation on or off |
| `workspaces.check_capabilities` (`CHECK_CAPABILITIES`, 0.42) | `{"workspace_id", "user_ids", "capability"}` | `{"workspace_id", "capability", "connectors_allowed", "results": [{"user_id", ...check_capability answer}]}` | Batch form, same rules |
| `workspaces.user_workspaces` (`USER_WORKSPACES`, 0.42) | `{"user_id"}` | `{"workspaces": [{"id", "name", "type", "connectors_allowed"}]}` | What `GET /` lists for that user (same query, `services.user_workspace_memberships`), read-only — for a consent screen rendered by another service |
| `workspaces.check_mandate` (`CHECK_MANDATE`) | `{"user_id"}` | `{"has_mandate": bool}` | Workspace-agnostic; no `connectors_allowed` (no workspace to read it from) |

**The connectors switch (0.42).** `settings.security.connectors_allowed`
(boolean, absent = true; `WorkspaceSecuritySettings.connectors_allowed`,
`services.connectors_allowed_for`) says whether a request a connected
third-party application makes on a member's behalf counts as that member
here. Changed through the workspace PATCH like any `security` key
(`workspace.security.manage` + step-up `sensitive`; an audit line
`security_settings_changed` with `{key: [before, after]}`); nothing is
revoked or emitted on a flip. Every per-(workspace, user) internal answer
carries `connectors_allowed` at its top level, member or not: the two
single Functions, every item and the top of the two batch Functions, the
internal HTTP read (`200` body and the not-a-member `404` body). A consumer
treats `false` as "not a member" for a delegated request and an answer
WITHOUT the field as no verdict. The public list and detail carry it per
workspace; a switched-off workspace is listed, flagged.

**Functions called** (name-addressed, `stapel_core.comm.call`; the provider's module is never imported):

| Function | Where | Notes |
|---|---|---|
| `profiles.set_display_name` | `services.set_profile_display_name` (0.21) | The roster's name edit. Authority is decided here — `members.role.change`, plus "only an owner renames an owner" — and the write is performed by the module that owns the data, same split as `billing.debit`. Floor: **stapel-profiles >= 0.10**. Neither a provider nor a route → `error.503.profiles_not_configured` (`contact_support`) and a startup warning (`stapel_workspaces.W001`); a call that was made and failed → `error.503.profiles_unavailable` (`wait_and_retry`) |
| `profiles.validate_display_name` | `serializers.DisplayNameUpdateRequestSerializer` via `services.check_display_name` (0.21) | The name canon, asked rather than copied. Best-effort: no provider means no canon applied here — never a locally invented rule |
| `profiles.display_names` | `services._fetch_profile_display_names` (0.21) | Roster names, one mechanism for both topologies; falls back to the `PROFILES_SERVICE_URL` HTTP batch |
| `billing.check_entitlement` / `billing.debit` | `entitlements.py` | Degrade-ALLOW when billing is absent |
| `auth.provision_user` / `auth.admin_reset_password` / `auth.apply_first_login_policies` / `auth.mfa_status` / `auth.issue_login_grant` | `services.py` | See the Services row |

### Erasure

This module is a stapel-gdpr **data owner**. Declare it, and what it owns
data about, in the host's settings:

```python
STAPEL_GDPR = {"DATA_OWNERS": {"workspaces": ["account", "workspace"]}}
```

The name `workspaces` is fixed (`erasure.GDPR_OWNER`), and it is the same
name `WorkspacesGDPRProvider.section` carries — one owner whichever
participation mode a deployment uses.

**What is erased, per subject.** `erasure.py` holds both, each idempotent
and each returning the `counts` its receipt carries:

| `subject_type` | `subject_key` | Removed |
|---|---|---|
| `account` | user id | Memberships; invitations the user sent that never became a membership; accepted invitations lose their `invited_by` link; provisioning saga rows lose `username`/`user_id` and keep the credits owed; owned workspaces reach `deleted_at` |
| `workspace` | workspace id | Memberships, invitations, the MFA enforcement record, provisioning operations, and the workspace row itself — name, slug, settings and owner link included |

**The purge window IS the request.** `delete_workspace` sets `deleted_at`
and emits `workspace.deleted` so peers can clean up while the id still
resolves; the tombstone exists for exactly that. `POST
/gdpr/api/v1/erasures {"subject_type": "workspace", "subject_key": ...}`
arriving afterwards is the signal that the window is over, so the row goes
with everything else. A host that wants a delay sets it as gdpr's
`ERASURE_SLA_DAYS` / its own purge task, not here.

**The protocol is core's, the erasure is this module's.** `apps.ready()`
calls `stapel_core.gdpr.register_gdpr_owner("workspaces", ("account",
"workspace"), erasure.erase_subject)`, which subscribes
`gdpr.erasure.requested`, `gdpr.owner.probe` and the deprecated
`user.deleted` around that one callable (0.33.0; before it this module
carried its own copy of the protocol, and core's provider bridge had to
yield to it — `gdpr.W012`). The probe is still answered by the subscriber
that erases, which is the only reason `gdpr.owner.alive` is evidence that
the path is *consumed* rather than that a container runs. Split them and
`gdpr.W006` / `GET /gdpr/api/v1/owners/health` would report a running
container instead. Deployment note: a service with this app installed and
declared in `DATA_OWNERS` must run a `consume_actions` process, or nothing
answers either event.

**What the receipt does NOT cover.** The membership journal is a stream in
the core event store (`AUDIT_STREAM`), and this module does not purge it on
an erasure: audit lines about an erased subject age out under
`STAPEL_EVENTSTORE` retention instead, and the counts above say so by
omission. The core primitive is not the obstacle — it has existed since
0.24.0 (`stapel_core.eventstore.purge(stream, filters={"workspace_id": …})`,
with the time bound optional since 0.35.0). What is missing is the call, in
`erase_subject`, and the core floor bump that comes with it: next minor.

### Django signals

Defined in `stapel_core.signals` (in-process only, no delivery guarantees — host
projects connect receivers freely; cross-service reactions must use the comm events):

| Signal | Sender | Kwargs | Sent from |
|---|---|---|---|
| `workspace_member_changed` | `WorkspaceMember` | `workspace`, `user`, `role`, `action` (`"added"` \| `"updated"` \| `"removed"`) | `services.create_workspace` (owner seed), `services.accept_invitation` (added), `views.MemberDetailView.patch` (updated), `views.MemberDetailView.delete` (removed) |

**Error localization** (i18n-shipping.md §5): `docs/errors.json` is the existing
en canon codegen artifact (the array of `{code, status, params, remediation,
en}` entries emitted by core's `generate_error_keys` from `errors.py`'s
`register_service_errors` call, plus the cross-cutting `verification`/`captcha`
keys). ru ships as a flat `translations/errors.ru.json` catalog with a
`translations/.state.json` provenance sidecar, and human-readable references
[Errors (EN)](docs/errors.en.md) · [Ошибки (RU)](docs/errors.ru.md). Semantics of
the i18n seams (library-standard §3.3 — MODULE.md states the merge semantics of
each key): the **error registry** is `dict.update`/**last-wins** (a host
`errors.py` autodiscovered after ours overrides an en text — and its raise-time
render — without a fork); the **locale catalogs** are discovered over
INSTALLED_APPS and merged **later-wins** (a host app's
`translations/errors.<lang>.json` overrides our texts, and an override MUST keep
the canon's `{param}` slots — gated). ru provenance is honest: 50 keys seeded
from the curated `stapel-translate` builtin fixtures (`origin: seed:stapel-builtin`,
no tokens spent), 2 keys machine-translated (`origin: llm`, unreviewed — the
gate's W-counter, cleared by `translate_catalogs --approve`). Gate + regenerate:
`tests/test_error_i18n.py` (`check_translation_catalogs` — E on
missing/stale/params/byte-instability); regenerate with
`STAPEL_REGEN_ERROR_I18N=1 pytest tests/test_error_i18n.py::test_regen` and commit
`translations/errors.ru.json`, `translations/.state.json`, `docs/errors.{en,ru}.md`.

### Contract emission — the `schema` + `flows` + `errors` triad

This module emits its **own** machine-readable API contract, per-module, so the
frontend codegen can read a committed, version-pinned artifact instead of
checking out the monolith aggregate at floating `main` (contract-pipeline.md
§2, verdict **A**: contract = a reviewable commit, like `docs/errors.json`
always was). Copied from stapel-auth's reference implementation. The triad
lives in `docs/`:

```
docs/schema.json   drf-spectacular OpenAPI, this module only, canonical /workspaces/api/ prefix
docs/flows.json    generate_flow_docs machine artifact — empty array (no @flow_step yet)
docs/errors.json   generate_error_keys registry (the original per-module etalon)
```

The emitted `schema.json` is **byte-identical to the monolith aggregate's
workspaces slice** — the 8 paths under `/workspaces/api/` plus their transitive
`$ref` component closure (self-contained: workspaces' own response/request
schemas + core's `StapelError`; no sibling module needed for closure, unlike
auth↔gdpr). `tests/test_contract.py::test_matches_monolith_workspaces_slice`
asserts it in the workspace (skipped in module CI, where the monolith isn't
checked out).

**Harness** (three small files, plus the shared mechanism in
`stapel_tools.codegen`):
- `_codegen_settings.py` — the single `settings.configure(**kwargs)` block,
  shared with `conftest.py` so the test instance and the codegen instance can
  never drift. `contract=True` swaps in the production `REST_FRAMEWORK` (DRF
  caches it on first access, so it must be right at configure time).
- `codegen_urls.py` — mounts `stapel_workspaces.urls` alone at the canonical
  `workspaces/api/` prefix, exactly as the monolith does (no sibling co-mount:
  workspaces is the only module under this prefix in
  `stapel-example-monolith/svc-app/core/urls.py`).
- `_codegen.py` — configures the instance on `codegen_urls`, forces
  `spectacular_settings.SCHEMA_PATH_PREFIX = "/"` (drf-spectacular derives
  operationIds from the common path prefix of all endpoints — `/` in the
  multi-module monolith, so operationIds keep the mount segment,
  `workspaces_api_*`), and **explicitly calls**
  `stapel_core.django.openapi.swagger._register_jwt_auth_extension()`. The
  monolith's own urls.py triggers this drf-spectacular security-scheme
  registration as a side effect of importing `get_dev_urls()`; auth's harness
  gets it for free only because its co-mounted `stapel_gdpr.urls` happens to
  call the same registration — workspaces has no such sibling, so the harness
  registers it directly. Without this, protected endpoints would emit without
  their monolith `security: [{"JWTCookieAuth": []}]` entry (a real
  byte-identity delta, not a `$ref` closure gap).

**Gate:** `make contract` re-emits; `make contract-check` regenerates into a
temp dir and diffs — identical discipline to `test_error_keys`. The
CI-enforced gate is `tests/test_contract.py` (pytest, run in the module's
venv). Regenerate after any serializer/view/url/error change:

    make contract        # or: python -m stapel_workspaces._codegen --out docs

then commit `docs/{schema,flows,errors}.json`.

### Admin categories (`stapel_core.access`, admin-suite AS-5)

`Workspace` and `WorkspaceMember` are business tables and stay undecorated (implicit
`@access.standard` — the doc's own worked example literally names `Workspace`, and
`WorkspaceMember` is the core membership/role table staff manage directly).

`WorkspaceInvitation` is decorated `@access.secret` and its `ModelAdmin` subclasses
`stapel_core.django.admin.base.StapelModelAdmin` (`secret_fields = ("token",)`,
pinned explicitly though pattern detection on the field name would also catch it).
Its `token` (`secrets.token_urlsafe(32)`, unique, single-use) is a bearer capability
— the invite-accept API endpoint deliberately never returns it in the response DTO,
only the notification email carries it — so plaintext exposure in the admin is the
same class of risk as `ScopeToken` (`stapel-core/django/gateway/models.py`), the
reference `@access.secret` precedent with the same `token` + `expires_at` +
`revoked_at` shape. `@access.ops` was considered and rejected: the admin layer's
read-only lockout for `ops` applies even to a superuser (`StapelModelAdmin.
has_add_permission` et al. hard-`return False`), and there is no application-level
revoke endpoint in this repo today — `revoked_at` is only ever set via a direct
admin edit (or GDPR bulk-delete of unaccepted invites) — so `ops` would remove the
only working revoke path. `@access.secret` keeps that path open to superusers while
masking the token from any lower-privileged staff view. Attribute-only change: no
migrations (`makemigrations workspaces --check --dry-run` reports no changes).

## Management commands

`workspaces_provision_space --owner <username|email> [--name] [--id]` founds a
workspace owned by an existing account (default id:
`DEFAULT_WORKSPACE_ID`); idempotent. `provision_space` is its deprecated alias:
it warns, and hands over to any other installed app that ships a command of that
name, whatever the app order. A host replacing the library behaviour subclasses
`workspaces_provision_space`'s `Command`. New commands here carry the
`workspaces_` prefix: Django has one namespace for command names.

## Anti-patterns

- **Don't import `stapel_workspaces` from another Stapel module** (and don't import
  other `stapel-*` modules here). Membership checks from elsewhere go through
  `comm.call("workspaces.check_membership")` or `stapel_core.django.workspaces`
  helpers; reactions go through the comm events or the signal.
- **Don't create/mutate `Workspace` / `WorkspaceMember` rows with raw ORM writes.**
  Use `services.create_workspace` / `accept_invitation` (or the HTTP API). They are
  atomic, emit the outbox events, send `workspace_member_changed`, and call
  `invalidate_membership_cache` — direct writes leave other services with a stale 30 s
  membership cache and skip every subscriber.
- **Don't hard-delete workspaces.** Deletion is soft (`deleted_at`); `Workspace.owner`
  is `on_delete=PROTECT` and GDPR erasure also soft-deletes. All queries here filter
  `deleted_at__isnull=True` — app-layer code must too.
- **Don't loosen the invitation contract.** Tokens are single-use (enforced with
  `select_for_update` in `accept_invitation`) and personal — `InvitationAcceptView`
  rejects a token whose anchor does not name the caller
  (`services.invitation_addressed_to`: the account's email with the token, its
  VERIFIED email without it — `me/invitations`, accept by id, `me/access` — or its
  VERIFIED phone either way). A custom accept flow must keep both properties.
- **Don't write host rows for an accepted invitation or an approved request in a
  `workspace.member_joined` subscriber.** Use `INVITATION_ACCEPT_HOOK` /
  `JOIN_REQUEST_APPROVE_HOOK`: they run in the membership's transaction, so there is
  never a member without the host's half (or the other way round).
- **Don't spell the lifecycle columns by hand.** "Accepted and not suspended"
  (and the four-timestamp invitation state) belong to `MembershipQuerySet` /
  `InvitationQuerySet` in `models.py`; `tests/test_lifecycle_predicates.py`
  fails the build on a raw `accepted_at__isnull` / `suspended_at__isnull` /
  `declined_at__isnull` / `revoked_at__isnull` in a query anywhere else. The
  nine hand-written copies this replaced disagreed with each other and one of
  them billed organizations for suspended members. If a place genuinely needs
  a *different* answer, add a named predicate and say what it means — do not
  re-copy the columns.

- **Don't re-implement the role hierarchy ad hoc.** Use `role_at_least` /
  `require_role` (or the core consumer-side helpers). In particular, keep the
  owner-only checks: any admin being able to grant OWNER, or the last owner being
  removable, breaks the module's invariants.
- **Don't rewrite view bodies to change payload shapes.** Use the serializer seam
  (subclass + `request_serializer_class` / `response_serializer_class` + remount the
  URL).
- **Don't fork to add workspace fields.** Use the `Workspace.settings` JSON bag or an
  app-layer side table; schema changes to `workspaces_*` tables are upstream.
- **Don't write non-idempotent subscribers.** Delivery is at-least-once, and
  `workspace.member_joined` is deliberately re-emitted for already-existing
  memberships.
- **Don't make invitation delivery load-bearing.** The invite notification is
  best-effort by design (`_send_invitation_notification` swallows failures); the
  invitation row is the source of truth — list/resend from it.

## App-layer override vs upstream contribution — rule of thumb

**App-layer override** (client-owned, no fork) when the change fits an extension point
above: reacting to workspace/membership changes (receivers on
`workspace_member_changed`, subscribers on `workspace.created` /
`workspace.member_joined` / `workspace.personal.created`), calling
`workspaces.check_membership` from other code, request/response payload shapes
(serializer seams + URL remount), extra per-workspace data (`Workspace.settings` JSON
or a side table with a FK), the invite link base (`FRONTEND_URL`), the invite email's
template/wording (the `"workspace.invitation"` notification is rendered by the
notifications stack, not here), transport (`STAPEL_COMM`).

**Upstream contribution** (Stapel-owned, via the contribution pipeline) when the change
alters module-owned contracts or invariants: new roles or hierarchy changes (enum +
mirrors + schema), fields/indexes/migrations on the `workspaces_*` tables, new or
changed emitted events and their schemas, new endpoints or comm functions,
invitation/last-owner/soft-delete logic, making hard-coded values configurable
(invitation expiry, storage quota, cache TTL — no seam exists today), introducing a
`STAPEL_WORKSPACES` `AppSettings` namespace, subscribing to `user.deletion_initiated`,
bug fixes anywhere in this repo.

If a needed seam does not exist, the seam itself is an upstream contribution; the code
that plugs into it stays app-layer.
