"""The batch membership equivalence and query-count tests, on PostgreSQL.

Same tests as ``tests/test_batch_membership.py`` (imported, so they cannot
drift), collected under the ``postgres`` marker: ``IN (...)`` over a UUID
column, the ordering of ``members_holding`` and the query counts are the
database's business, and SQLite is not the database a deployment runs.

Run: ``STAPEL_WORKSPACES_TEST_DATABASE=postgres pytest -m postgres`` (the CI
job ``postgres``); deselected otherwise.
"""
import pytest

from tests.test_batch_membership import *  # noqa: F401,F403 - re-collected here
from tests.test_batch_membership import crowd, matrix, mfa_down, mfa_matrix  # noqa: F401

pytestmark = [pytest.mark.postgres, pytest.mark.django_db]


@pytest.fixture(autouse=True)
def _postgres_only():
    from django.db import connection

    if connection.vendor != "postgresql":
        pytest.fail("run with STAPEL_WORKSPACES_TEST_DATABASE=postgres (marker 'postgres')")
