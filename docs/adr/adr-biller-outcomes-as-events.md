# ADR: Biller Integration reports what a biller said through a port and an event

- **Status:** accepted
- **Owner:** Biller Integration module

## Context

A biller answers in three ways: at once (the answer to `pay()`), later by callback (TopUpNet), and
later still when we ask again or read the settlement file (Unknown payments). The payment state
machine and the wallet belong to Payment Processing. Biller Integration must tell it what happened,
and Payment Processing already calls Biller Integration to pay, so a direct call back would make the
two modules depend on each other.

## Options

| Option | Good | Bad |
|--------|------|-----|
| 1. Biller Integration imports Payment Processing and calls it | Simple | Circular dependency; both modules change together |
| 2. A port (interface) that Payment Processing implements, called in the same process | No new component; easy to test with a fake | Callback, retry worker and reconciliation run in different processes, so they cannot call code that lives in the API process |
| 3. **A port whose implementation publishes an event** (`biller.outcome` on RabbitMQ) | Works from the API and from the workers; Payment Processing is not called while a callback waits; the transport can change without touching callers | An event can arrive twice; the consumer must be idempotent |
| 4. A shared table that Payment Processing polls | No broker | Polling delay; two modules share one table |

## Decision

Option 3. `PaymentOutcomePort` (`app/billers/ports.py`) is the interface; `BrokerOutcomePort`
(`app/billers/events.py`) publishes `biller.outcome` to the exchange `paylink.events`. The
answer to a direct `pay()` call is simply the return value, with no event.

The event has `event_id`, `reference`, `outcome` (`CONFIRMED` or `REFUSED`), `reason_code` and
`biller_reference`. Payment Processing consumes the queue `payments.biller-outcomes` and moves the
payment (`confirm` or `fail`).

Data ownership: `settlement_*`, `reconciliation_*`, `callback_logs` and `retry_attempts` belong to
Biller Integration and Reconciliation. Nobody else reads them. Reconciliation reads payments only through
`PaymentQueryPort`.

## Consequences

- Delivery is at least once. A duplicate `biller.outcome` is harmless if Payment Processing treats an
  invalid transition (for example `confirm` on a Completed payment) as "already done". The state machine
  already refuses the second transition.
- If RabbitMQ is down, the callback endpoint answers 500 and the callback log is not saved, so a biller that
  retries a callback that got an error will call again (the brief does not say whether TopUpNet does). The event is published before the database commit, so a failed commit can cause a duplicate
  event, never a lost one.
- Events can arrive in any order across payments. For one payment there is one definite answer.
- The consumer of `payments.biller-outcomes` is `workers/payments_worker.py` (container `payments-worker`). It applies
  the answer with `PaymentService.apply_biller_outcome`, commits, and then publishes `payment.completed` or
  `payment.failed` for Notifications. An event it cannot handle is rejected without requeue.