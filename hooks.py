"""Host seams of the membership-entry flows (0.41).

Three settings, each a dotted path or a callable (``None`` = no hook):

``STAPEL_WORKSPACES["INVITATION_ACCEPT_HOOK"]``
    ``hook(*, invitation, member, user, created) -> None`` — inside the
    transaction of ``services.accept_invitation``, after the membership row
    exists. ``invitation.payload`` is the data the inviter attached.
``STAPEL_WORKSPACES["JOIN_REQUEST_VALIDATOR"]``
    ``validator(*, workspace, user, payload) -> dict | None`` — before a
    join request is written. Returns the payload to store (``None`` keeps
    the one sent).
``STAPEL_WORKSPACES["JOIN_REQUEST_APPROVE_HOOK"]``
    ``hook(*, join_request, member, actor, created) -> None`` — inside the
    transaction of ``services.approve_join_request``, after the membership
    row exists.

A hook refuses with :class:`HookRefused`, naming an error key the host
registered (``register_service_errors``); the endpoint answers with that key
and status. Any other exception is a failure. In both cases the transaction
the hook runs in rolls back whole: no membership without the host's half of
the same fact.
"""
from __future__ import annotations

import json

from .conf import payload_max_bytes, workspaces_settings


class HookRefused(Exception):
    """A host hook said no, in its own words.

    ``error_key`` is the host's registered error key, ``status`` the HTTP
    status to answer with (4xx), ``params`` its template parameters.
    """

    def __init__(self, error_key: str, *, status: int = 400, params: dict | None = None):
        self.error_key = error_key
        self.status = status
        self.params = params or {}
        super().__init__(error_key)


class PayloadTooLarge(ValueError):
    """A payload serializes to more than ``PAYLOAD_MAX_BYTES``."""


def check_payload(payload) -> dict:
    """Normalise an opaque payload: a JSON object within the size ceiling."""
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise TypeError("payload must be a JSON object")
    size = len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())
    if size > payload_max_bytes():
        raise PayloadTooLarge(size)
    return payload


def _hook(name: str):
    hook = getattr(workspaces_settings, name)
    return hook if callable(hook) else None


def run_invitation_accept_hook(*, invitation, member, user, created: bool) -> None:
    hook = _hook("INVITATION_ACCEPT_HOOK")
    if hook is not None:
        hook(invitation=invitation, member=member, user=user, created=created)


def run_join_request_validator(*, workspace, user, payload: dict) -> dict:
    validator = _hook("JOIN_REQUEST_VALIDATOR")
    if validator is None:
        return payload
    cleaned = validator(workspace=workspace, user=user, payload=payload)
    return check_payload(payload if cleaned is None else cleaned)


def run_join_request_approve_hook(*, join_request, member, actor, created: bool) -> None:
    hook = _hook("JOIN_REQUEST_APPROVE_HOOK")
    if hook is not None:
        hook(join_request=join_request, member=member, actor=actor, created=created)


__all__ = [
    "HookRefused",
    "PayloadTooLarge",
    "check_payload",
    "run_invitation_accept_hook",
    "run_join_request_validator",
    "run_join_request_approve_hook",
]
