import threading
from unittest import mock
from uuid import UUID

import pytest
from django.db import connection, transaction
from pytest_django.fixtures import Settings

from core.exceptions import InvariantViolation
from core.models import OutboxMessage
from core.services import enqueue_message
from core.tasks import dispatch_outbox

TASK_NAME = "orders.send_order_confirmation"


@pytest.mark.django_db(transaction=True)
def test_rolled_back_transaction_leaves_no_message() -> None:
    with pytest.raises(RuntimeError), transaction.atomic():
        enqueue_message(TASK_NAME, {"order_id": 1})
        raise RuntimeError("the business change failed after the message was recorded")

    assert not OutboxMessage.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_committed_message_is_stored_unpublished() -> None:
    with transaction.atomic():
        message = enqueue_message(TASK_NAME, {"order_id": 1})

    stored = OutboxMessage.objects.get(pk=message.pk)
    assert stored.published_at is None
    assert stored.attempts == 0
    assert stored.payload == {"order_id": 1}


@pytest.mark.django_db(transaction=True)
def test_enqueueing_outside_a_transaction_is_refused() -> None:
    with pytest.raises(InvariantViolation):
        enqueue_message(TASK_NAME, {"order_id": 1})


@pytest.mark.django_db
def test_dispatcher_publishes_and_marks_the_message_sent() -> None:
    with transaction.atomic():
        message = enqueue_message(TASK_NAME, {"order_id": 1})

    with mock.patch.object(dispatch_outbox.app, "send_task") as send_task:
        assert dispatch_outbox() == 1

    send_task.assert_called_once_with(
        TASK_NAME, kwargs={"message_id": str(message.id), "order_id": 1}
    )
    message.refresh_from_db()
    assert message.published_at is not None
    assert message.attempts == 0


@pytest.mark.django_db
def test_broker_failure_leaves_the_message_unpublished_and_counted() -> None:
    with transaction.atomic():
        message = enqueue_message(TASK_NAME, {"order_id": 1})

    with mock.patch.object(
        dispatch_outbox.app, "send_task", side_effect=OSError("broker unreachable")
    ):
        assert dispatch_outbox() == 0

    message.refresh_from_db()
    assert message.published_at is None
    assert message.failed_at is None
    assert message.attempts == 1
    assert "broker unreachable" in message.last_error


@pytest.mark.django_db
def test_a_message_that_ran_out_of_attempts_stops_blocking_the_ones_behind_it(
    settings: Settings,
) -> None:
    settings.OUTBOX_MAX_ATTEMPTS = 1
    with transaction.atomic():
        poisoned = enqueue_message("orders.no_such_task", {"order_id": 1})

    with mock.patch.object(
        dispatch_outbox.app, "send_task", side_effect=OSError("unregistered task")
    ):
        assert dispatch_outbox() == 0

    poisoned.refresh_from_db()
    assert poisoned.failed_at is not None

    with transaction.atomic():
        newer = enqueue_message(TASK_NAME, {"order_id": 2})

    # A batch of one: the newer message can only go out if the older, failed one is no
    # longer selected at all. This is the starvation the attempt ceiling exists to stop.
    with (
        mock.patch("core.tasks.OUTBOX_BATCH_SIZE", 1),
        mock.patch.object(dispatch_outbox.app, "send_task") as send_task,
    ):
        assert dispatch_outbox() == 1

    send_task.assert_called_once_with(
        TASK_NAME, kwargs={"order_id": 2, "message_id": str(newer.id)}
    )
    poisoned.refresh_from_db()
    assert poisoned.attempts == 1


@pytest.mark.django_db(transaction=True)
def test_a_payload_carrying_message_id_is_refused() -> None:
    with pytest.raises(InvariantViolation), transaction.atomic():
        enqueue_message(TASK_NAME, {"order_id": 1, "message_id": "forged"})


@pytest.mark.django_db
def test_the_row_identifier_wins_over_a_payload_key_of_the_same_name() -> None:
    message = OutboxMessage.objects.create(
        task_name=TASK_NAME, payload={"order_id": 1, "message_id": "forged"}
    )

    with mock.patch.object(dispatch_outbox.app, "send_task") as send_task:
        assert dispatch_outbox() == 1

    send_task.assert_called_once_with(
        TASK_NAME, kwargs={"order_id": 1, "message_id": str(message.id)}
    )


@pytest.mark.django_db(transaction=True)
def test_two_dispatchers_do_not_claim_the_same_message() -> None:
    with transaction.atomic():
        message = enqueue_message(TASK_NAME, {"order_id": 1})

    holding_the_lock = threading.Event()
    may_commit = threading.Event()
    claimed: dict[str, list[UUID]] = {}

    def claim(dispatcher: str, hold: bool) -> None:
        try:
            with transaction.atomic():
                claimed[dispatcher] = list(
                    OutboxMessage.objects.select_for_update(skip_locked=True)
                    .filter(published_at__isnull=True)
                    .order_by("created_at")
                    .values_list("id", flat=True)
                )
                if hold:
                    holding_the_lock.set()
                    may_commit.wait(timeout=10)
        finally:
            connection.close()

    first = threading.Thread(target=claim, args=("first", True))
    first.start()
    assert holding_the_lock.wait(timeout=10)

    second = threading.Thread(target=claim, args=("second", False))
    second.start()
    second.join(timeout=10)

    may_commit.set()
    first.join(timeout=10)

    assert claimed["first"] == [message.id]
    assert claimed["second"] == []
