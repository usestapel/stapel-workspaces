"""Build the URLconf and the runtime OpenAPI schema a deployment would get.

The suite's own mount (``conftest_urls.py``) runs with every surface on
(``_codegen_settings.FULL_SURFACE`` / ``SUITE_OPEN_DEFAULTS``); the helpers
here rebuild ``stapel_workspaces.urls`` under a given ``STAPEL_WORKSPACES``
against the SHIPPED defaults, so a test reads what a host gets.
"""
import contextlib
import functools
import importlib
import json
import re
import subprocess
import sys
import types
from pathlib import Path

from django.test import override_settings
from django.urls import Resolver404, include, path, resolve

from stapel_workspaces import urls as ws_urls
from stapel_workspaces import urls_v1

REPO = Path(__file__).resolve().parent.parent
MOUNT = "/workspaces/api/v1/"
SCHEMA_PREFIX = "/workspaces/api/v1/"

_SAMPLES = {
    "uuid": "00000000-0000-4000-8000-000000000001",
    "str": "sample-token",
}


def concrete(route: str) -> str:
    """``<uuid:workspace_id>/members`` -> a path that route resolves."""
    return re.sub(r"<(\w+):\w+>", lambda m: _SAMPLES[m.group(1)], route)


def schema_key(route: str) -> str:
    """``<uuid:workspace_id>/members`` -> ``/workspaces/api/v1/{workspace_id}/members``."""
    return SCHEMA_PREFIX + re.sub(r"<\w+:(\w+)>", r"{\1}", route)


def _reload():
    importlib.reload(urls_v1)
    importlib.reload(ws_urls)


@contextlib.contextmanager
def shipped_defaults():
    """Put the product defaults back on the settings object for the block
    (the suite overlays open ones), restore the suite's afterwards."""
    from stapel_workspaces.conf import DEFAULTS, workspaces_settings

    saved = dict(workspaces_settings.defaults)
    workspaces_settings.defaults.clear()
    workspaces_settings.defaults.update(DEFAULTS)
    workspaces_settings.reload()
    try:
        yield
    finally:
        workspaces_settings.defaults.clear()
        workspaces_settings.defaults.update(saved)
        workspaces_settings.reload()
        _reload()
        from django.urls import clear_url_caches

        clear_url_caches()


class Surface:
    """One configuration's URLconf, its route list and its runtime schema."""

    def __init__(self, urlconf, schema, routes):
        self.urlconf = urlconf
        self.schema = schema
        #: The module-relative routes ``urls_v1`` mounted, in order.
        self.routes = routes

    def resolves(self, route: str) -> bool:
        try:
            resolve(MOUNT + concrete(route), urlconf=self.urlconf)
            return True
        except Resolver404:
            return False

    def in_schema(self, route: str) -> bool:
        return schema_key(route) in self.schema["paths"]

    def _request_component(self, route: str, method: str) -> dict:
        op = self.schema["paths"][schema_key(route)][method]
        ref = op["requestBody"]["content"]["application/json"]["schema"]["$ref"]
        return self.schema["components"]["schemas"][ref.rsplit("/", 1)[1]]

    def request_properties(self, route: str, method: str = "post") -> set[str]:
        """Property names of the JSON request body of *method* on *route*."""
        return set(self._request_component(route, method).get("properties", {}))

    def request_required(self, route: str, method: str = "post") -> set[str]:
        """Required property names of the JSON request body of *method* on *route*."""
        return set(self._request_component(route, method).get("required", []))


#: Generates the schema in a fresh process: drf-spectacular's
#: ``@extend_schema`` binds each view's schema class at import time, so the
#: suite's process (no spectacular DEFAULT_SCHEMA_CLASS) cannot produce it.
#: The probe boots the contract harness (``_codegen._configure``) with
#: ``STAPEL_WORKSPACES`` set to the configuration under test.
_SCHEMA_PROBE = """
import json, sys
from django.conf import settings
from stapel_workspaces._codegen_settings import settings_kwargs
kwargs = settings_kwargs(root_urlconf="stapel_workspaces.codegen_urls", contract=True)
kwargs["STAPEL_WORKSPACES"] = json.loads(sys.argv[1])
settings.configure(**kwargs)
from stapel_workspaces._codegen import _configure
_configure()
from drf_spectacular.generators import SchemaGenerator
json.dump(SchemaGenerator().get_schema(request=None, public=True), sys.stdout)
"""


@functools.lru_cache(maxsize=None)
def _runtime_schema(config_json: str) -> dict:
    done = subprocess.run(
        [sys.executable, "-c", _SCHEMA_PROBE, config_json],
        cwd=str(REPO), capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr[-4000:]
    return json.loads(done.stdout)


def runtime_schema(config: dict) -> dict:
    """The OpenAPI schema a deployment with ``STAPEL_WORKSPACES=config``
    generates at runtime (shipped defaults underneath)."""
    return _runtime_schema(json.dumps(config, sort_keys=True))


@contextlib.contextmanager
def surface(config: dict):
    """The URLconf, its routes and the runtime OpenAPI schema under
    ``STAPEL_WORKSPACES=config``, against the shipped defaults.

    Resolve inside the block: the URLconf is rebuilt for the suite on exit.
    """
    schema = runtime_schema(config)
    with shipped_defaults(), override_settings(STAPEL_WORKSPACES=config):
        _reload()
        module = types.ModuleType("_surface_by_config_urls")
        module.urlpatterns = [path("workspaces/api/", include(ws_urls))]
        yield Surface(module, schema, [str(p.pattern) for p in urls_v1.urlpatterns])
