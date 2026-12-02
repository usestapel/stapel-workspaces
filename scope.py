"""The request's workspace, for other modules' scope providers.

Chat, tasks, video and posts each ship a ``ScopeProvider`` seam with a
single-scope default; a deployment that has workspaces must swap it
(``stapel_chat.E005``, ``stapel_tasks.E007``, ``stapel_video.E009``). Those
providers all ask the same three questions — which workspace is this request
in, is this user a member of it, does the member hold a capability — and this
module answers them once, so a host's provider is a few one-line methods
instead of a private copy of the membership rules.

The active workspace of a request:

1. the ``X-Workspace-Id`` header, when the caller holds an active membership
   there. A header naming a workspace the caller is not in yields ``""`` —
   never a silent fall back to another workspace;
2. else the caller's preferred workspace (``PUT me/preferred-workspace``);
3. else ``STAPEL_WORKSPACES["DEFAULT_WORKSPACE_ID"]`` when the caller is a
   member there;
4. else the caller's only active workspace;
5. else ``""``: no scope. A provider lists nothing and refuses writes.

Every answer goes through :func:`permissions.get_membership`, so suspension,
soft deletion and the MFA door apply here exactly as they do everywhere else.
"""
from __future__ import annotations

import uuid

from . import permissions
from .permissions import get_membership, has_capability

#: The header a client sends to say which workspace it is acting in.
WORKSPACE_HEADER = "X-Workspace-Id"
_META_KEY = "HTTP_" + WORKSPACE_HEADER.upper().replace("-", "_")
_CACHE_ATTR = "_stapel_active_workspace_id"


def _user_id(user):
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    if getattr(user, "is_anonymous", False):
        return None
    return getattr(user, "pk", None)


def _as_uuid(value) -> str:
    try:
        return str(uuid.UUID(str(value).strip()))
    except (TypeError, ValueError, AttributeError):
        return ""


def is_member(user, workspace_id) -> bool:
    """True if *user* holds an active membership in *workspace_id*.

    Takes a user, not a request: sockets and Functions ask it too. An empty
    or malformed id is nobody's workspace.
    """
    uid = _user_id(user)
    key = _as_uuid(workspace_id)
    return bool(uid and key) and get_membership(key, uid) is not None


def grants(user, workspace_id, capability: str) -> bool:
    """True if *user*'s active membership in *workspace_id* grants *capability*."""
    uid = _user_id(user)
    key = _as_uuid(workspace_id)
    return bool(uid and key and capability) and has_capability(key, uid, capability)


def members_among(user_ids, workspace_id) -> set:
    """The subset of *user_ids* that :func:`is_member` admits.

    Ids in, the same ids out (as given — strings stay strings). One query
    however many ids: the fan-out form of :func:`is_member`.
    """
    key = _as_uuid(workspace_id)
    if not key:
        return set()
    return permissions.members_of(key, user_ids)


def holders_among(user_ids, workspace_id, capability: str) -> set:
    """The subset of *user_ids* that :func:`grants` answers True for, in one
    query however many ids."""
    key = _as_uuid(workspace_id)
    if not key or not capability:
        return set()
    return permissions.holders_of(key, capability, user_ids)


def _fallback_workspace_id(uid) -> str:
    from .conf import workspaces_settings
    from .models import WorkspaceMember

    rows = WorkspaceMember.objects.active().filter(
        user_id=uid, workspace__deleted_at__isnull=True,
    )
    preferred = rows.filter(is_preferred=True).values_list("workspace_id", flat=True).first()
    if preferred and get_membership(preferred, uid) is not None:
        return str(preferred)
    default = _as_uuid(getattr(workspaces_settings, "DEFAULT_WORKSPACE_ID", "") or "")
    if default and get_membership(default, uid) is not None:
        return default
    only = list(rows.values_list("workspace_id", flat=True)[:2])
    if len(only) == 1 and get_membership(only[0], uid) is not None:
        return str(only[0])
    return ""


def active_workspace_id(request) -> str:
    """The workspace *request* acts in, or ``""`` (see the module docstring).

    Remembered on the request: a page of results asks once.
    """
    cached = getattr(request, _CACHE_ATTR, None)
    if cached is not None:
        return cached
    uid = _user_id(getattr(request, "user", None))
    answer = ""
    if uid:
        raw = (getattr(request, "META", {}) or {}).get(_META_KEY, "")
        if raw:
            wanted = _as_uuid(raw)
            answer = wanted if wanted and get_membership(wanted, uid) is not None else ""
        else:
            answer = _fallback_workspace_id(uid)
    try:
        setattr(request, _CACHE_ATTR, answer)
    except AttributeError:
        pass
    return answer


class WorkspaceScope:
    """Mixin for a module's ``ScopeProvider`` in a deployment with workspaces.

    Mixed in front of the module's base class, it supplies the answers; the
    host's subclass maps them onto that module's method names::

        class ChatScopeProvider(WorkspaceScope, stapel_chat.scope.ScopeProvider):
            def resolve(self, request):
                return self.workspace_of(request)
            def filter(self, queryset, request):
                return self.only_workspace(queryset, request)
            def is_scope_member(self, user, scope_key):
                return self.member_of(user, scope_key)
    """

    scope_field = "scope_key"

    def workspace_of(self, request) -> str:
        return active_workspace_id(request)

    def member_of(self, user, workspace_id) -> bool:
        return is_member(user, workspace_id)

    def grants(self, user, workspace_id, capability: str) -> bool:
        return grants(user, workspace_id, capability)

    def members_among(self, user_ids, workspace_id) -> set:
        """The subset of *user_ids* that are members of *workspace_id* — the
        batch :meth:`member_of`, one query (chat's ``scope_members``)."""
        return members_among(user_ids, workspace_id)

    def holders_among(self, user_ids, workspace_id, capability: str) -> set:
        """The subset of *user_ids* holding *capability* in *workspace_id* —
        the batch :meth:`grants` (chat's ``capability_holders``)."""
        return holders_among(user_ids, workspace_id, capability)

    def members_holding(self, scope_key, capability: str, limit: int) -> list[str]:
        """Up to *limit* member ids of *scope_key* holding *capability*.

        Named and shaped as stapel-posts' ``ScopeProvider.members_holding``,
        so a posts provider built on this mixin answers it as is.
        """
        key = _as_uuid(scope_key)
        if not key or not capability:
            return []
        return permissions.members_holding(key, capability, limit)

    def only_workspace(self, queryset, request, field: str | None = None):
        """*queryset* narrowed to the request's workspace; empty without one."""
        key = self.workspace_of(request)
        if not key:
            return queryset.none()
        return queryset.filter(**{field or self.scope_field: key})


__all__ = [
    "WORKSPACE_HEADER", "WorkspaceScope", "active_workspace_id", "grants",
    "holders_among", "is_member", "members_among",
]
