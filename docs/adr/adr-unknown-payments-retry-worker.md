# ADR: Unknown payments are re-queried by a worker driven by events, with the settlement file as the safety net

- **Status:** proposed
- **Owner:** Reconciliation module

## Context

A payment that gets no answer within 10 seconds becomes Unknown. The money stays held. We must ask the
biller again after 1, 5 and 15 minutes, and after that wait for the settlement file. A restart of the
API must not lose these retries, and the payment request must never wait for them.

## Options

| Option | Good | Bad |
|--------|------|-----|
| 1. Timers inside the API process | Simplest | Lost at every restart; cannot scale |
| 2. A job that scans the `payments` table every minute | No events | Reads a table that another module owns; needs a query on every run |
| 3. **A worker that consumes `payment.unknown` events and keeps the plan in its own table** | Survives restarts; owns its data; several workers can run together; plan can be cancelled and inspected | Needs the event to carry `reference` and `biller_code`; one more container |
| 4. RabbitMQ delayed messages (TTL and dead-letter queues) | No table | Hard to inspect or cancel; more broker setup |

## Decision

Option 3. `workers/reconciliation_worker.py` consumes `reconciliation.events`:

- `payment.unknown` plans three rows in `retry_attempts` (delays 1, 5, 15 minutes, configurable with
  `RETRY_DELAYS_MINUTES`). A second event for the same payment plans nothing.
- `payment.completed` or `payment.failed` cancel the pending rows of that payment.
- Every 5 seconds the worker runs the rows that are due (`FOR UPDATE SKIP LOCKED`, so two workers never run
  the same row) and publishes the answer as `biller.outcome` (see
  `adr-biller-outcomes-as-events.md`). A definite answer cancels the rows that are left.
- After the third attempt a payment that is still Unknown waits for the settlement file, which confirms it if
  the biller lists it and fails it if the biller does not.

The `payment.unknown` event must carry `payment_id`, `reference` (the reference sent to the biller) and
`biller_code` (the biller name in lower case).

## Consequences

- Availability: if the worker is down, retries run late, they are not lost. If a `payment.unknown` event is
  rejected, there are no retries and the settlement file is the only way out, up to one day later.
- Performance: the payment request only publishes an event. The retry delay is accurate to about 5 seconds.
- Modifiability: a biller without an adapter is marked `UNKNOWN_BILLER` and does not block the others; a new
  biller needs only its adapter.
- A payment is never refunded while it is Unknown. Only a definite refusal, or a settlement file that does not
  list it, makes it Failed.
