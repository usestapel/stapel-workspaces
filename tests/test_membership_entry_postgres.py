"""Membership entry under real concurrency (PostgreSQL only).

SQLite serialises writers and ignores ``SELECT ... FOR UPDATE``, so the
SQLite suite reproduces races by committing the competing transition inside
the decision window. These tests race real transactions instead: threads
with their own connections, released together by a barrier.

Run: ``STAPEL_WORKSPACES_TEST_DATABASE=postgres pytest -m postgres`` (the CI
job ``postgres``); deselected otherwise.
"""

import threading

import pytest

from stapel_workspaces import services
from stapel_workspaces.models import JoinRequest, JoinRequestStatus, WorkspaceMember

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]


@pytest.fixture(autouse=True)
def _postgres_only():
    from django.db import connection

    if connection.vendor != "postgresql":
        pytest.fail("run with STAPEL_WORKSPACES_TEST_DATABASE=postgres (marker 'postgres')")


def _user(name):
    from stapel_core.django.users.models import User

    return User.objects.create_user(
        username=name, email=f"{name}@example.com", password="testpass-1234"
    )


def _race(*calls):
    """Run each callable in its own thread and connection, released together.

    Returns ``[(result, exception), ...]`` in the order given.
    """
    from django.db import connection

    barrier = threading.Barrier(len(calls))
    outcomes = [None] * len(calls)

    def run(i, call):
        try:
            barrier.wait()
            outcomes[i] = (call(), None)
        except Exception as exc:  # noqa: BLE001 - the outcome is the subject
            outcomes[i] = (None, exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return outcomes


@pytest.fixture
def org():
    owner = _user("owner")
    ws = services.create_workspace(user=owner, name="Pine Hill", type="work")
    return ws, owner


def test_simultaneous_identical_submits_file_one_request(org):
    ws, _ = org
    person = _user("person")
    outcomes = _race(*[
        lambda: services.submit_join_request(workspace=ws, user=person, payload={"unit": "14"})
        for _ in range(8)
    ])
    assert [exc for _, exc in outcomes] == [None] * 8
    ids = {jr.pk for (jr, _created), _ in outcomes}
    assert len(ids) == 1
    assert sum(created for (_jr, created), _ in outcomes) == 1
    assert JoinRequest.objects.filter(workspace=ws, user=person).count() == 1


def test_simultaneous_different_submits_keep_one_pending(org):
    ws, _ = org
    person = _user("person")
    outcomes = _race(*[
        (lambda n=n: services.submit_join_request(
            workspace=ws, user=person, payload={"unit": str(n)}
        ))
        for n in range(8)
    ])
    created = [r for r, exc in outcomes if exc is None]
    refused = [exc for _, exc in outcomes if exc is not None]
    assert len(created) == 1 and created[0][1] is True
    assert len(refused) == 7
    assert all(isinstance(exc, services.JoinRequestPending) for exc in refused)
    assert JoinRequest.objects.filter(workspace=ws, user=person).pending().count() == 1


@pytest.mark.parametrize("attempt", range(10))
def test_approve_racing_cancel_has_exactly_one_winner(org, attempt):
    ws, owner = org
    person = _user(f"person{attempt}")
    jr, _ = services.submit_join_request(workspace=ws, user=person, payload={})
    (approved, approve_exc), (cancelled, cancel_exc) = _race(
        lambda: services.approve_join_request(
            join_request=JoinRequest.objects.get(pk=jr.pk), actor=owner, role="member"
        ),
        lambda: services.cancel_join_request(
            join_request=JoinRequest.objects.get(pk=jr.pk), user=person
        ),
    )
    jr.refresh_from_db()
    is_member = WorkspaceMember.objects.filter(workspace=ws, user=person).exists()
    if approve_exc is None:
        assert isinstance(cancel_exc, services.JoinRequestNotPending)
        assert jr.status == JoinRequestStatus.APPROVED and is_member
    else:
        assert isinstance(approve_exc, services.JoinRequestNotPending), approve_exc
        assert cancel_exc is None
        assert jr.status == JoinRequestStatus.CANCELLED and not is_member


def test_double_approve_joins_once(org):
    ws, owner = org
    person = _user("person")
    jr, _ = services.submit_join_request(workspace=ws, user=person, payload={})
    outcomes = _race(*[
        lambda: services.approve_join_request(
            join_request=JoinRequest.objects.get(pk=jr.pk), actor=owner, role="member"
        )
        for _ in range(4)
    ])
    winners = [r for r, exc in outcomes if exc is None]
    losers = [exc for _, exc in outcomes if exc is not None]
    assert len(winners) == 1
    assert all(isinstance(exc, services.JoinRequestNotPending) for exc in losers)
    assert WorkspaceMember.objects.filter(workspace=ws, user=person).count() == 1
