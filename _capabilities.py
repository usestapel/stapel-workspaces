"""stapel-workspaces capabilities.json emitter — thin shim over stapel_tools.capabilities.

The axis rules are module-level so ``tests/test_contract.py`` reads the same
ones the emitter uses.
"""
from pathlib import Path

from stapel_tools.capabilities import axis_group_rules, run_capabilities_cli


#: Which settings keys are configuration AXES. ROLES / CAPABILITY_LEVELS are
#: merge-registry extension points (curated in docs/capabilities.meta.json),
#: the rest tuning. STREET_LANDING_MODE is behavioural (no URL block); the
#: ``WORKSPACES_*`` route axes mount URL blocks. WORKSPACE_CREATE_POLICY is
#: a policy the create view answers, not an axis.
def IS_AXIS(key):  # noqa: N802 - a rule, exported under the name it is used by
    return key == "STREET_LANDING_MODE" or key.startswith("WORKSPACES_")


AXIS_GROUP = axis_group_rules(
    exact={
        "STREET_LANDING_MODE": "workspaces.landing",
        "WORKSPACES_INVITATIONS": "workspaces.invitations",
        "WORKSPACES_PHONE_INVITATIONS": "workspaces.invitations",
        "WORKSPACES_MY_INVITATIONS": "workspaces.invitations",
        "WORKSPACES_JOIN_CODES": "workspaces.join_codes",
        "WORKSPACES_PROVISIONING": "workspaces.provisioning",
        "WORKSPACES_INTERNAL_API": "workspaces.internal",
    }
)


def main(argv=None):
    from stapel_workspaces._codegen import _configure

    _configure()
    from stapel_workspaces.conf import DEFAULTS
    from stapel_workspaces.urls import GATE_REGISTRY

    return run_capabilities_cli(
        argv,
        repo=Path(__file__).resolve().parent,
        canonical_prefix="/workspaces/api/v1",
        defaults=DEFAULTS,
        registry=GATE_REGISTRY,
        is_axis=IS_AXIS,
        axis_group=AXIS_GROUP,
        prog="stapel-workspaces-capabilities",
    )


if __name__ == "__main__":
    raise SystemExit(main())
