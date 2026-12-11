"""Root URLconf for stapel-workspaces — v1 canon mount (api-versioning.md §2, §6).

Canon: ``/<mod>/api/v1/...`` — the version segment sits right after ``api/``.
Hosts keep mounting ``include('stapel_workspaces.urls')`` under their
``.../api/`` prefix; this module contributes the mandatory ``v1/``
sub-prefix. The URL set and the per-block factories live in ``urls_v1.py``;
the factories and the gate registry are re-exported here so a host
assembling its own URLconf imports them from ``stapel_workspaces.urls``
(mount the factory output under your own ``v1/`` prefix).
"""
from django.urls import include, path

from stapel_workspaces.urls_v1 import (  # noqa: F401  (re-export, see docstring)
    GATE_REGISTRY,
    get_access_urls,
    get_capabilities_urls,
    get_error_keys_urls,
    get_internal_urls,
    get_invitations_urls,
    get_join_codes_urls,
    get_members_urls,
    get_my_invitations_urls,
    get_provisioning_urls,
    get_workspaces_urls,
)

__all__ = [
    'GATE_REGISTRY',
    'get_access_urls', 'get_capabilities_urls', 'get_error_keys_urls',
    'get_internal_urls', 'get_invitations_urls', 'get_join_codes_urls',
    'get_members_urls', 'get_my_invitations_urls', 'get_provisioning_urls',
    'get_workspaces_urls',
    'urlpatterns',
]

urlpatterns = [
    path('v1/', include('stapel_workspaces.urls_v1')),
]
