"""Consumer of the ``reconciliation.events`` queue (RabbitMQ).

It runs as its own container, next to the notifications worker:

* ``payment.unknown``   plans the re-queries (after 1, 5 and 15 minutes) of that payment;
* ``payment.completed`` / ``payment.failed`` stop the pending re-queries of that payment;
* every few seconds it runs the re-queries that are due and publishes the biller's answer
  as a ``biller.outcome`` event for Payment Processing.

A payment still Unknown after the last re-query waits for the settlement file.
The ``payment.unknown`` event must carry ``payment_id``, ``reference`` (the reference sent
to the biller) and ``biller_code`` (the biller name in lower case, e.g. ``electroco``).
"""
import json
import os
import time
from datetime import datetime, timezone

import pika

from app.billers.events import BrokerOutcomePort, declare_outcome_queue
from app.billers.factory import BillerAdapterFactory, load_config
from app.billers.retry import cancel_retries, run_due_retries, schedule_retries
from app.database import SessionLocal
from app.messaging.topology import RECONCILIATION_QUEUE

TICK_SECONDS = 5


class EventError(Exception):
    """The event cannot be handled: it is rejected without requeue."""


def _require(event: dict, *names: str) -> None:
    for name in names:
        if event.get(name) in (None, ""):
            raise EventError(f"event has no {name}")


def handle_event(db, body: bytes, now: datetime) -> str:
    try:
        event = json.loads(body.decode("utf-8"))
    except ValueError as error:
        raise EventError(f"not JSON: {error}") from error
    if not isinstance(event, dict):
        raise EventError("event is not an object")

    _require(event, "event_type")
    event_type = event["event_type"]
    if event_type == "payment.unknown":
        _require(event, "payment_id", "reference", "biller_code")
        planned = schedule_retries(
            db, event["payment_id"], event["reference"], event["biller_code"].lower(), now
        )
        return "scheduled" if planned else "already_scheduled"
    if event_type in ("payment.completed", "payment.failed"):
        _require(event, "payment_id")
        return "cancelled" if cancel_retries(db, event["payment_id"], now) else "ignored"
    return "ignored"


def run_tick(db, now: datetime, factory, port) -> int:
    return run_due_retries(db, now, factory, port)


def handle_message(ch, method, properties, body):
    """Ack when the event is handled, reject (no requeue) when it cannot be."""
    db = SessionLocal()
    try:
        result = handle_event(db, body, datetime.now(timezone.utc))
        db.commit()
    except Exception as error:
        db.rollback()
        print(f"Reconciliation event error: {error}")
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
        return False
    finally:
        db.close()

    ch.basic_ack(delivery_tag=method.delivery_tag)
    print(f"Reconciliation event handled: {result}")
    return True


def tick() -> None:
    db = SessionLocal()
    try:
        ran = run_tick(
            db, datetime.now(timezone.utc), BillerAdapterFactory(load_config()), BrokerOutcomePort()
        )
        db.commit()
        if ran:
            print(f"Re-queried {ran} unknown payment(s)")
    except Exception as error:
        db.rollback()
        print(f"Retry tick failed: {error}")
    finally:
        db.close()


def main():
    rabbitmq_url = os.getenv("RABBITMQ_URL", "amqp://guest:guest@localhost:5672/")

    while True:
        connection = None
        try:
            connection = pika.BlockingConnection(pika.URLParameters(rabbitmq_url))
            channel = connection.channel()
            declare_outcome_queue(channel)  # also declares the shared topology
            channel.basic_qos(prefetch_count=1)

            print("Reconciliation worker is waiting for events...")
            last_tick = 0.0
            for method, properties, body in channel.consume(
                RECONCILIATION_QUEUE, inactivity_timeout=TICK_SECONDS
            ):
                if method is not None:
                    handle_message(channel, method, properties, body)
                if time.monotonic() - last_tick >= TICK_SECONDS:
                    tick()
                    last_tick = time.monotonic()

        except pika.exceptions.AMQPConnectionError:
            print("RabbitMQ unavailable. Retrying in 5 seconds...")
            time.sleep(5)

        finally:
            if connection and connection.is_open:
                connection.close()


if __name__ == "__main__":
    main()
