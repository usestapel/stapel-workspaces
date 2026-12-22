"""Found a workspace from the command line: ``manage.py workspaces_provision_space``.

The instance's default workspace (``STAPEL_WORKSPACES["DEFAULT_WORKSPACE_ID"]``)
defines who owns the instance, so under the ``instance_owner`` creation policy
the first one cannot come through the API. This creates it, owned by an
existing account. Idempotent: an existing workspace is left as it is, so the
command doubles as a bootstrap seed.

    python manage.py workspaces_provision_space --owner admin
    python manage.py workspaces_provision_space --owner ops@example.com --name "Acme" --id <uuid>

``--id`` defaults to ``DEFAULT_WORKSPACE_ID``. Without ``--owner`` (a bootstrap
with no admin in its env) the command does nothing and says so.
"""
import uuid

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from stapel_workspaces.conf import workspaces_settings
from stapel_workspaces.services import provision_space


class Command(BaseCommand):
    help = "Create a workspace (default: the instance's DEFAULT_WORKSPACE_ID) owned by an existing account"

    def add_arguments(self, parser):
        parser.add_argument("--owner", default="", help="Username or email of the owning account")
        parser.add_argument("--name", default="Workspace", help="Name of a newly created workspace")
        parser.add_argument("--id", dest="workspace_id", default="",
                            help="Workspace id (default: STAPEL_WORKSPACES['DEFAULT_WORKSPACE_ID'])")

    def handle(self, *args, **options):
        owner_ref = (options["owner"] or "").strip()
        if not owner_ref:
            self.stdout.write("workspaces_provision_space: no --owner given, nothing to do")
            return
        raw_id = (options["workspace_id"] or str(workspaces_settings.DEFAULT_WORKSPACE_ID or "")).strip()
        if not raw_id:
            raise CommandError(
                "workspaces_provision_space: no workspace id — pass --id or set "
                "STAPEL_WORKSPACES['DEFAULT_WORKSPACE_ID']"
            )
        try:
            workspace_id = uuid.UUID(raw_id)
        except ValueError as exc:
            raise CommandError(f"workspaces_provision_space: {raw_id!r} is not a UUID") from exc
        user_model = get_user_model()
        owner = user_model.objects.filter(
            Q(**{user_model.USERNAME_FIELD: owner_ref}) | Q(email__iexact=owner_ref)
        ).first()
        if owner is None:
            raise CommandError(f"workspaces_provision_space: no account {owner_ref!r}")
        workspace, created = provision_space(owner=owner, name=options["name"], workspace_id=workspace_id)
        verb = "created" if created else "exists"
        self.stdout.write(f"workspaces_provision_space: {workspace.id} {verb} ({workspace.name!r}, owner {workspace.owner_id})")
