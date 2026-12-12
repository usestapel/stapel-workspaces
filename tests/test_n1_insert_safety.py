"""A schema migrated to this release still takes INSERTs from the previous one.

Hosts migrate first and roll processes after, so for a while a process
running the previous release writes to the new schema. Its INSERT names only
the columns it knows. A NOT NULL column added since then must carry its
default in the database (``db_default``); a Python ``default`` is invisible
to the old process and the row fails with a NOT NULL violation.

The INSERTs here are raw SQL that leave the new columns out, as the previous
release does. On SQLite the table comes from the models; on PostgreSQL
(``STAPEL_WORKSPACES_TEST_DATABASE=postgres``) from the migrations, so the
same tests check the migration that sets the database defaults.
"""

import importlib
import pkgutil
from datetime import timedelta

import pytest
from django.db import connection, migrations as dj_migrations
from django.db.models import NOT_PROVIDED
from django.utils import timezone

from stapel_workspaces import migrations as ws_migrations
from stapel_workspaces import services
from stapel_workspaces.models import WorkspaceInvitation

#: The last migration of 0.38.1, the oldest release a host may still run
#: beside this one. Columns added or altered after it are audited.
BASELINE = "0013_storage_delta_receipt"

#: The audit of the migrations after BASELINE: NOT NULL columns with a
#: Python default, on tables the previous release writes to.
AUDITED = {
    ("workspaceinvitation", "email"),
    ("workspaceinvitation", "payload"),
    ("workspaceinvitation", "phone"),
}


def _user(name):
    from stapel_core.django.users.models import User

    return User.objects.create_user(
        username=name, email=f"{name}@example.com", password="testpass-1234"
    )


def _insert_without(obj, omitted):
    """INSERT ``obj`` by raw SQL, naming every column except ``omitted``."""
    fields = [
        f for f in obj._meta.concrete_fields if f.name not in omitted
    ]
    values = [
        f.get_db_prep_save(f.pre_save(obj, add=True), connection) for f in fields
    ]
    qn = connection.ops.quote_name
    sql = "INSERT INTO {} ({}) VALUES ({})".format(
        qn(obj._meta.db_table),
        ", ".join(qn(f.column) for f in fields),
        ", ".join(["%s"] * len(fields)),
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, values)


@pytest.fixture
def workspace():
    owner = _user("owner")
    return services.create_workspace(user=owner, name="Pine Hill", type="work")


def _invitation(workspace, **kwargs):
    return WorkspaceInvitation(
        workspace=workspace,
        token=kwargs.pop("token", "t" * 64),
        expires_at=timezone.now() + timedelta(days=7),
        **kwargs,
    )


@pytest.mark.django_db
def test_previous_release_invitation_insert_succeeds(workspace):
    # 0.38.1 knows email but neither phone nor payload.
    obj = _invitation(workspace, email="guest@example.com")
    _insert_without(obj, {"phone", "payload"})

    row = WorkspaceInvitation.objects.get(pk=obj.pk)
    assert row.email == "guest@example.com"
    assert row.phone == ""
    assert row.payload == {}


@pytest.mark.django_db
def test_insert_without_email_takes_the_database_default(workspace):
    obj = _invitation(workspace, phone="+79991234567", token="p" * 64)
    _insert_without(obj, {"email", "payload"})

    row = WorkspaceInvitation.objects.get(pk=obj.pk)
    assert row.email == ""
    assert row.phone == "+79991234567"
    assert row.payload == {}


def _migrations_after_baseline():
    names = sorted(
        m.name for m in pkgutil.iter_modules(ws_migrations.__path__)
        if m.name[:4].isdigit()
    )
    assert BASELINE in names
    for name in names[names.index(BASELINE) + 1:]:
        yield importlib.import_module(f"{ws_migrations.__name__}.{name}").Migration


def _not_null_with_python_default(field):
    return not field.null and field.has_default()


def test_every_not_null_column_added_after_the_baseline_has_a_db_default():
    from django.apps import apps

    found = set()
    last_op = {}
    for migration in _migrations_after_baseline():
        for op in migration.operations:
            if isinstance(op, (dj_migrations.AddField, dj_migrations.AlterField)):
                key = (op.model_name_lower, op.name_lower)
                last_op[key] = op.field
                if _not_null_with_python_default(op.field):
                    found.add(key)

    assert AUDITED <= found

    for model_name, field_name in sorted(found):
        model_field = apps.get_model("workspaces", model_name)._meta.get_field(field_name)
        assert model_field.db_default is not NOT_PROVIDED, (model_name, field_name)
        db_value = getattr(model_field.db_default, "value", model_field.db_default)
        assert db_value == model_field.get_default(), (model_name, field_name)
        assert last_op[(model_name, field_name)].db_default is not NOT_PROVIDED, (
            f"{model_name}.{field_name}: the last migration touching it leaves "
            "no database default"
        )
