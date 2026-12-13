
EXCHANGE = "paylink.events"

NOTIFICATIONS_QUEUE = "notifications.events"
RECONCILIATION_QUEUE = "reconciliation.events"


def declare_topology(channel):
    channel.exchange_declare(
        exchange=EXCHANGE,
        exchange_type="topic",
        durable=True,
    )

    channel.queue_declare(
        queue=NOTIFICATIONS_QUEUE,
        durable=True,
    )

    channel.queue_declare(
        queue=RECONCILIATION_QUEUE,
        durable=True,
    )

    channel.queue_bind(
        exchange=EXCHANGE,
        queue=NOTIFICATIONS_QUEUE,
        routing_key="payment.*",
    )

    channel.queue_bind(
        exchange=EXCHANGE,
        queue=RECONCILIATION_QUEUE,
        routing_key="payment.*",
    )
