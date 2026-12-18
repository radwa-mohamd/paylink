# Report section: Notifications, message broker, CI/CD and README (Nourhan)

## What I built

- Notifications module: table `notifications` (its own migration `0004_notifications.py`),
  `NotificationService` (create, deliver, retry), mock SMS and push providers, and 2 REST endpoints
  (`GET /notifications/{id}`, `GET /notifications/payment/{payment_id}`).
- Events: `payment.completed` (SMS and push), `payment.failed` (SMS with the reason) and
  `payment.unknown` (SMS "being processed").
- Retry rule (FR-23): one first attempt plus 3 retries, then the notification is marked `UNDELIVERED`.
  The numbers are configurable with `NOTIFICATION_MAX_RETRIES` and `NOTIFICATION_RETRY_DELAY_SECONDS`.
- Duplicate events are harmless: a notification is unique per `(event_id, channel)`.
- Message broker: RabbitMQ (topic exchange `paylink.events`, queues `notifications.events` and
  `reconciliation.events`), a publisher with confirms, and a worker container for notifications.
  Decision record: `docs/adr/adr-notifications-via-rabbitmq.md`.
- Pattern: Observer (`docs/patterns/observer-notifications.md`).
- Docker: one image for the API and the worker; `docker compose up` starts `db`, `rabbitmq`, `app`
  and `notifications-worker`. The API runs the migrations before it starts.
- CI/CD: lint, tests with a coverage gate of 70%, image build, a compose smoke test that sends an
  event through RabbitMQ and waits for the notification, and a deploy job on `main` with a health
  check and a rollback.
- README: how to run, test, migrate, deploy and roll back.

## Tests

- 35 automated tests for this part: 14 service tests, 5 observer, 6 messaging, 6 worker, 4 API.
- Coverage of this part: 93% (notifications and messaging 100%; the endless consumer loop in
  `workers/notifications_worker.py` is not covered because it needs a real broker; the pipeline
  covers it with the end-to-end smoke test).
- Whole project at the time of writing: 62 tests, 92% coverage.
- Hard case 5 (SMS provider down): `test_hard_case_5_sms_provider_down_payment_event_is_still_handled`.
  The event is acknowledged, the SMS is retried 4 times and marked `UNDELIVERED`, the push is sent.
- Hard case 3 (clear reason in the SMS): `test_failed_payment_message_gives_the_reason`.
- Hard case 2 (customer told the payment is being processed):
  `test_unknown_payment_tells_the_customer_it_is_being_processed`.

## Design decisions

- The payment only publishes an event; it never waits for the SMS. A failed SMS cannot fail a payment.
- Notifications are stored before they are sent, so every attempt and error can be seen in the database.
- The worker acknowledges a message only after it is handled and rejects a bad message without
  requeue so that one bad message cannot block the queue.

## Open points

- The payment module must call `publish_payment_event` and put `phone` and `device_token` in the event.
- Only SMS and push are implemented; e-mail would be a new provider in `providers.py`.

## Lessons about AI

AI helped me with implementation, debugging, and integration. In Entry 6, it reviewed the RabbitMQ configuration and improved message publishing. In Entry 7, it identified the missing notifications router. In Entry 8, it helped troubleshoot the RabbitMQ health check, and in Entry 9, it identified that `publish_payment_event` was defined but not called by the payment module.

However, some suggestions required further verification. I checked the actual Docker configuration, fixed issues that were not covered by the initial review, and tested database connectivity before applying the suggested fix (Entries 6, 8, and 10).

**My main lesson:** AI saved time and helped identify issues, but its suggestions were not always complete. I had to review the code, run tests, inspect logs, and verify the results before accepting its recommendations.