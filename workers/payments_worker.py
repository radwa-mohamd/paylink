"""Consumer of the ``payments.biller-outcomes`` queue (RabbitMQ).

Biller Integration publishes ``biller.outcome`` when a biller gives a definite answer later:
a TopUpNet callback, a re-query of an Unknown payment, or a settlement file. This worker
applies the answer to the payment (Completed, or Failed and then Refunded) and publishes
the ``payment.completed`` / ``payment.failed`` event for Notifications.

A duplicate event is harmless: a payment in a final state does not move again.
"""
import json
import os
import time

import pika

from app.billers.base import BillerResult, Outcome
from app.billers.events import OUTCOME_QUEUE, declare_outcome_queue
from app.database import SessionLocal
from app.payments.service import PaymentNotFoundError, PaymentService


class EventError(Exception):
    """The event cannot be handled: it is rejected without requeue."""


def _service() -> PaymentService:
    from app.billers.dependencies import get_biller_factory

    return PaymentService(biller_factory=get_biller_factory())


def process_outcome(db, body: bytes, service: PaymentService) -> str:
    """Apply one ``biller.outcome`` event. Returns the state of the payment afterwards."""
    try:
        event = json.loads(body.decode("utf-8"))
    except ValueError as error:
        raise EventError(f"not JSON: {error}") from error
    if not isinstance(event, dict) or event.get("event_type") != "biller.outcome":
        raise EventError("not a biller.outcome event")
    reference = event.get("reference")
    if not reference:
        raise EventError("event has no reference")
    try:
        outcome = Outcome(event.get("outcome"))
    except ValueError as error:
        raise EventError(f"unknown outcome {event.get('outcome')!r}") from error

    result = BillerResult(
        outcome,
        reason_code=event.get("reason_code"),
        biller_reference=event.get("biller_reference"),
    )
    try:
        payment, notification = service.apply_biller_outcome(db, reference, result)
        db.commit()
    except PaymentNotFoundError as error:
        db.rollback()
        raise EventError(str(error)) from error
    except Exception:
        db.rollback()
        raise
    service.publish_event_safely(notification)  # after the commit; never raises
    return payment.state.value


def handle_message(ch, method, properties, body):
    """Ack when the event is handled, reject (no requeue) when it cannot be."""
    db = SessionLocal()
    try:
        state = process_outcome(db, body, _service())
    except Exception as error:
        print(f"Biller outcome error: {error}")
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
        return False
    finally:
        db.close()
    ch.basic_ack(delivery_tag=method.delivery_tag)
    print(f"Biller outcome applied, payment is {state}")
    return True


def main():
    rabbitmq_url = os.getenv("RABBITMQ_URL", "amqp://guest:guest@localhost:5672/")
    while True:
        connection = None
        try:
            connection = pika.BlockingConnection(pika.URLParameters(rabbitmq_url))
            channel = connection.channel()
            declare_outcome_queue(channel)
            channel.basic_qos(prefetch_count=1)
            channel.basic_consume(queue=OUTCOME_QUEUE, on_message_callback=handle_message)
            print("Payments worker is waiting for biller outcomes...")
            channel.start_consuming()
        except pika.exceptions.AMQPConnectionError:
            print("RabbitMQ unavailable. Retrying in 5 seconds...")
            time.sleep(5)
        finally:
            if connection and connection.is_open:
                connection.close()


if __name__ == "__main__":
    main()