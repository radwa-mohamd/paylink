# Report section: Biller Integration, Reconciliation and the ElectroCo v2 change (Jana)

## What I built

- Biller Integration (`app/billers/`): the `BillerAdapter` interface and three adapters, ElectroCo
  (REST/JSON, v1 and v2), AquaCo (XML, its own error codes) and TopUpNet (asynchronous, callback). A
  `BillerAdapterFactory` builds the adapter from configuration. NetCo (batch CSV, optional) is not built.
- Timeout and unknown answers: a call that gets no answer in 10 seconds, a refused connection, an HTTP 5xx or an
  unreadable answer is `NO_ANSWER`, never a refusal, so a payment that may have been paid is never refunded.
- Retries of Unknown payments after 1, 5 and 15 minutes (`app/billers/retry.py`, Command pattern).
- TopUpNet callback endpoint with a signature check, a log of every callback, and a database rule that lets only
  one valid first callback per reference through (hard case 6).
- Reconciliation (`app/reconciliation/`): import of a settlement file (CSV), comparison with PayLink's payments,
  four kinds of difference (`STATUS`, `AMOUNT`, `UNKNOWN_TO_PAYLINK`, `MISSING_IN_FILE`), resolution of Unknown
  payments, and a report for support.
- 6 REST endpoints: `POST /callbacks/topupnet`, `POST /reconciliation/settlement-files`,
  `POST /reconciliation/settlement-files/{id}/run`, `GET /reconciliation/reports/{id}`,
  `GET /reconciliation/differences`, `PATCH /reconciliation/differences/{id}`.
- 6 tables in `alembic/versions/0003_biller_integration_reconciliation.py`: `settlement_files`,
  `settlement_rows`, `reconciliation_reports`, `reconciliation_differences`, `callback_logs`, `retry_attempts`.
- Event-driven part: Biller Integration publishes `biller.outcome` events, and a `reconciliation-worker`
  container consumes `reconciliation.events` (`workers/reconciliation_worker.py`). Decision records:
  `docs/adr/adr-biller-outcomes-as-events.md` and `docs/adr/adr-unknown-payments-retry-worker.md`.
- Mock billers for ElectroCo (v1 and v2), AquaCo and TopUpNet (`app/mocks/`), started by `docker compose up`. They
  can be told to answer slowly, refuse, or send a callback twice (`POST /_control`).
- Change request ElectroCo v2: `docs/change-request-electroco-v2.md` lists the four files that changed.
- Pattern: Adapter and Factory (`docs/patterns/adapter-factory-billers.md`).

## Tests

- 107 automated tests for this part, in 14 files. The whole project has 252 tests.
- Coverage: Biller Integration 92%, Reconciliation 95%, mocks 85%, reconciliation worker 61%; all my code 88%.
  The whole project is at 91%.
- Not covered by an automated test: the consumer loop and the periodic tick in
  `workers/reconciliation_worker.py`. I ran them by hand against a real RabbitMQ and PostgreSQL: a
  `payment.unknown` event led to a re-query of the ElectroCo mock over signed v2 HTTP and a `biller.outcome`
  event for a confirmed payment and for one the biller did not know.

| Hard case | Test |
|-----------|------|
| 2. ElectroCo takes 12 seconds | `tests/test_electroco_adapter.py::test_slow_electroco_gives_no_answer` (adapter says `NO_ANSWER`); the change to Unknown and the held money belong to Payment Processing |
| 3. AquaCo refuses with an error code | `tests/test_aquaco_adapter.py::test_error_code_is_mapped_to_a_clear_reason` (adapter side) |
| 6. TopUpNet calls the callback twice | `tests/test_topupnet_callbacks.py::test_duplicate_callback_is_ignored_and_logged` and `tests/test_callback_api.py::test_duplicate_callback_gets_200_and_changes_nothing`; also run end to end with the mock |
| 7. Settlement file lists a Failed payment | `tests/test_reconciliation_logic.py::test_file_lists_a_payment_paylink_has_as_failed` and `tests/test_reconciliation_api.py::test_upload_run_and_read_the_report` |
| 8. A new biller is added | `tests/test_biller_factory.py::test_new_biller_needs_only_a_new_adapter_and_configuration`; the real example is ElectroCo v2 |

TDD: the failing test came first for the ElectroCo adapter (it failed with `ModuleNotFoundError`), for ElectroCo
v2, and for the broker events and the worker. See the commit history of the feature branch.

## Design decisions

- An adapter only says what the biller said. Payment Processing owns the payment state machine and the wallet.
- Money is exact: `Decimal` everywhere, and v2 refuses an amount that is not a whole number of piasters.
- A payment in Unknown is never refunded by my code. Only a definite refusal, or a settlement file that does not
  list it, makes it Failed.
- Reconciliation reads payments through `PaymentQueryPort`. It does not touch the `payments` table.
- Quality analysis of my part: availability (a biller outage gives `NO_ANSWER` for that biller only; the others
  keep working; the worker can be down without losing retries), modifiability (a new biller is one adapter and one
  configuration entry; ElectroCo v2 changed four files), performance (callbacks and retries run outside the
  payment request; the adapters are blocking `httpx` calls and 100 payments per second was not measured).

## Open points

- `PaymentQueryPort` is not implemented yet (it needs the `payments` table), so `POST
  /reconciliation/settlement-files/{id}/run` answers 501 until Payment Processing provides it.
- Nothing consumes the queue `payments.biller-outcomes` yet: Payment Processing must read it and call `confirm` or
  `fail` on the payment. Until then the events wait in the queue.
- The `payment.unknown` event must carry `payment_id`, `reference` and `biller_code` (lower case) so the worker can
  plan the retries.
- The contracts of the three billers and of ElectroCo v2 are my own choice (the brief gives only behaviours).
- The audit record for a payment changed by reconciliation is written by Payment Processing, not by my modules.
- Seed the catalog once so the TopUpNet callback finds its biller: `docker compose exec app python -m app.catalog.seed`.

## Lessons about AI

(Numbers come from my prompt log, 8 entries: 3 in Phase 1 and 5 in Phase 2. Check them against the log.)

- The AI made 7 mistakes that I or the tests found. Phase 1: an AquaCo overpayment became Rejected, which the
  life cycle does not allow, and an invented performance number. Phase 2: only `TimeoutException` was caught, so a
  500 looked like a refusal; the ER had no column to find duplicate callbacks; `httpx` was missing from the runtime
  requirements; a queue was declared too late; an empty event was silently ignored.
- Real tools found what reading did not: the Postgres migration, a real RabbitMQ and the real mock servers found
  the queue problem and confirmed the timeout, which a fake transport cannot prove.
- The AI wrote the biller contracts and the v2 signature scheme itself. I accepted them as a working choice, not as a fact.
