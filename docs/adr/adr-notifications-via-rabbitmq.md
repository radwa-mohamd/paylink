# ADR: Notifications are delivered through a message broker (RabbitMQ)

- **Status:** accepted
- **Owner:** Notifications module

## Context

When a payment completes, fails or becomes Unknown, the customer must get an SMS and a push
message (FR-20 to FR-24). Sending is slow and unreliable: the SMS provider can be down
(hard case 5). A payment must never fail or wait because a message could not be sent.
The brief asks us to move Notifications to an event-driven style in Phase 2.

## Options

| Option | Good | Bad |
|--------|------|-----|
| 1. Call the notification code directly inside the payment request | Simplest, no new component | A slow or failing provider slows or breaks the payment; retries block the request |
| 2. In-process events (a thread or background task in the API) | No new container | Events are lost when the API restarts; cannot scale or restart the notifier alone |
| 3. Outbox table in the database, polled by a worker | No new component, no lost events | Polling adds delay and load on PostgreSQL; we build the delivery logic ourselves |
| 4. **RabbitMQ** with a separate worker container | Durable queue, the payment only publishes and continues, worker can be restarted or scaled, a second queue is ready for Reconciliation | One more container to run and monitor |
| 5. Kafka | Very high throughput, replayable log | Much heavier to run than our load needs; more to learn |

## Decision

Option 4. The payment side publishes a JSON event (`payment.completed`, `payment.failed`,
`payment.unknown`) to the topic exchange `paylink.events`. The queue `notifications.events`
is bound with `payment.*` and a worker container consumes it. The queue
`reconciliation.events` is declared with the same binding for the Reconciliation module.

Details that make it safe:

- Messages are persistent and the exchange and queues are durable.
- The publisher uses confirms, so a lost message is noticed.
- Duplicate events are harmless: a notification is unique per `(event_id, channel)`.
- The worker acknowledges a message only after it is handled; a message it cannot handle is
  rejected without requeue, so one bad message cannot block the queue.
- Failed sends are retried 3 times (one first attempt plus 3 retries, configurable) and then marked
  `UNDELIVERED`; the failure never reaches the payment.

## Consequences

- Performance: the payment request only publishes one message, so notification speed does not
  affect payment time.
- Availability: if the worker or the SMS provider is down, events wait in the queue and the payment
  still completes. If RabbitMQ itself is down, publishing fails and the payment code must treat that
  as a non-fatal error (it must not roll back the payment).
- Modifiability: a new channel or a new consumer is added without touching the payment code.
- Cost: one more container in `docker-compose.yml` and in the pipeline.