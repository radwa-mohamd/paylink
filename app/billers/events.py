"""Biller Integration tells Payment Processing what a biller said, as an event.

The event `biller.outcome` goes to the topic exchange `paylink.events`. Payment Processing
reads it from the queue `payments.biller-outcomes` and moves the payment (confirm or fail).
A duplicate event must be harmless: the payment state machine refuses a second transition.
"""
import json
import os
import uuid

import pika

from app.billers.base import BillerResult, Outcome
from app.messaging.topology import EXCHANGE, declare_topology

OUTCOME_ROUTING_KEY = "biller.outcome"
OUTCOME_QUEUE = "payments.biller-outcomes"

DEFINITE = (Outcome.CONFIRMED, Outcome.REFUSED)


def declare_outcome_queue(channel) -> None:
    declare_topology(channel)
    channel.queue_declare(queue=OUTCOME_QUEUE, durable=True)
    channel.queue_bind(exchange=EXCHANGE, queue=OUTCOME_QUEUE, routing_key=OUTCOME_ROUTING_KEY)


class BrokerOutcomePort:
    """PaymentOutcomePort that publishes the biller's answer to RabbitMQ."""

    def report_outcome(self, reference: str, result: BillerResult) -> None:
        if result.outcome not in DEFINITE:
            raise ValueError(f"only a definite answer can be reported, not {result.outcome.value}")

        event = {
            "event_id": str(uuid.uuid4()),
            "event_type": OUTCOME_ROUTING_KEY,
            "reference": reference,
            "outcome": result.outcome.value,
            "reason_code": result.reason_code,
            "biller_reference": result.biller_reference,
        }
        url = os.getenv("RABBITMQ_URL", "amqp://guest:guest@localhost:5672/")
        connection = pika.BlockingConnection(pika.URLParameters(url))
        try:
            channel = connection.channel()
            declare_outcome_queue(channel)
            channel.confirm_delivery()
            channel.basic_publish(
                exchange=EXCHANGE,
                routing_key=OUTCOME_ROUTING_KEY,
                body=json.dumps(event),
                properties=pika.BasicProperties(
                    delivery_mode=2,
                    content_type="application/json",
                    message_id=event["event_id"],
                    type=OUTCOME_ROUTING_KEY,
                ),
                mandatory=True,
            )
        finally:
            connection.close()
