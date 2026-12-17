import json
import os

import pika

from app.messaging.topology import EXCHANGE, declare_topology

SUPPORTED_EVENT_TYPES = {
    "payment.completed",
    "payment.failed",
    "payment.unknown",
    "payment.refunded",
}


def publish_payment_event(event: dict) -> None:
    required_fields = {
        "event_id",
        "event_type",
        "payment_id",
        "customer_id",
    }

    missing_fields = required_fields - event.keys()

    if missing_fields:
        raise ValueError(
            f"Missing event fields: {', '.join(sorted(missing_fields))}"
        )

    event_type = event["event_type"]

    if event_type not in SUPPORTED_EVENT_TYPES:
        raise ValueError(f"Unsupported event type: {event_type}")

    rabbitmq_url = os.getenv(
        "RABBITMQ_URL",
        "amqp://guest:guest@localhost:5672/",
    )

    parameters = pika.URLParameters(rabbitmq_url)
    connection = pika.BlockingConnection(parameters)

    try:
        channel = connection.channel()

        declare_topology(channel)

        channel.confirm_delivery()

        message = json.dumps(event, default=str)

        channel.basic_publish(
            exchange=EXCHANGE,
            routing_key=event_type,
            body=message,
            properties=pika.BasicProperties(
                delivery_mode=2,
                content_type="application/json",
                message_id=str(event["event_id"]),
                type=event_type,
            ),
            mandatory=True,
        )

    finally:
        connection.close()