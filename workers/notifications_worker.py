"""Consumer of the ``notifications.events`` queue (RabbitMQ).

The payment side publishes events; this worker runs as its own container and
turns each event into notifications through the observer bus.
"""

import json
import os
import time

import pika

from app.database import SessionLocal
from app.messaging.topology import (
    NOTIFICATIONS_QUEUE,
    declare_topology,
)
from app.notifications.observer import EventBus, PaymentEventObserver


def build_bus() -> EventBus:
    bus = EventBus()
    bus.subscribe(PaymentEventObserver())
    return bus


_bus = build_bus()


def process_event(body: bytes, bus: EventBus | None = None):
    event = json.loads(body.decode("utf-8"))

    recipients = {
        "SMS": event.get("phone", ""),
        "PUSH": event.get("device_token", ""),
    }

    db = SessionLocal()

    try:
        (bus or _bus).publish(db, event, recipients)
    finally:
        db.close()


def handle_message(ch, method, properties, body):
    """Ack when the event is handled, reject (no requeue) when it cannot be."""
    try:
        process_event(body)
    except Exception as error:
        print(f"Notification error: {error}")
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
        return False

    ch.basic_ack(delivery_tag=method.delivery_tag)
    print("Notification processed successfully")
    return True


def main():
    rabbitmq_url = os.getenv(
        "RABBITMQ_URL",
        "amqp://guest:guest@localhost:5672/",
    )

    while True:
        connection = None

        try:
            connection = pika.BlockingConnection(pika.URLParameters(rabbitmq_url))
            channel = connection.channel()
            declare_topology(channel)
            channel.basic_qos(prefetch_count=1)
            channel.basic_consume(
                queue=NOTIFICATIONS_QUEUE,
                on_message_callback=handle_message,
            )

            print("Notifications worker is waiting for events...")
            channel.start_consuming()

        except pika.exceptions.AMQPConnectionError:
            print("RabbitMQ unavailable. Retrying in 5 seconds...")
            time.sleep(5)

        finally:
            if connection and connection.is_open:
                connection.close()


if __name__ == "__main__":
    main()