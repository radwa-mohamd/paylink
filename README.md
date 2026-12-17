# PayLink

PayLink is a bill-payment and wallet backend for a company in Egypt (similar to Fawry or Vodafone Cash).
Customers pay utility bills (electricity, water, mobile top-up, internet) from a digital wallet.
The main goal is to be correct with money: no double charges and no negative balances.

Year Work Project, Faculty of Computers and Information, Cairo University.

## Team

| # | Member | Main area |
|---|--------|-----------|
| 1 | Radwa | Accounts, Wallet, Biller Catalog, Fees |
| 2 | Habiba | Payment Processing, Fraud Checks |
| 3 | Jana | Biller Integration, Reconciliation |
| 4 | Nourhan | Notifications, DevOps, Admin |

## Project status

- [x] Phase 1: requirements, design, DevOps foundation
- [x] Phase 2: system, tests, architecture evolution, change request, pipeline

## Run it (two commands)

You need Docker and Docker Compose.

    git clone <repository-url> && cd paylink
    docker compose up --build

Wait until the services are healthy, then open:

| What | URL |
|------|-----|
| API documentation (OpenAPI / Swagger) | http://localhost:8000/docs |
| Health check | http://localhost:8000/health |
| RabbitMQ management (guest / guest) | http://localhost:15672 |
| ElectroCo mock | http://localhost:9001/docs |
| AquaCo mock | http://localhost:9002/docs |
| TopUpNet mock | http://localhost:9003/docs |

The app container runs `alembic upgrade head` on start, so the tables are created automatically.
Stop everything with `docker compose down` (add `-v` to delete the database volume).

## Architecture

A modular monolith (FastAPI + PostgreSQL) with two event-driven workers connected through RabbitMQ.

    app                  FastAPI application (API + domain logic)
    notifications-worker consumes payment events, sends SMS / email / push with retry
    reconciliation-worker re-queries Unknown payments and compares settlement files
    db                   PostgreSQL 16
    rabbitmq             message broker
    electroco-mock, aquaco-mock, topupnet-mock   the three billers

Modules (each has its own package, tests and public interface):

| Module | Folder | Responsibility |
|--------|--------|----------------|
| Accounts and Wallet | `app/wallet` | customers, wallets, ledger, holds, top-ups, limits |
| Biller Catalog | `app/catalog` | billers, services, fee lookup, admin endpoints |
| Payment Processing | `app/payments` | payment life cycle (State), idempotency, fraud chain |
| Biller Integration | `app/billers` | one adapter per biller, timeout, retries, callbacks |
| Fees and Commissions | `app/fees` | fixed, percentage, tiered and promotion fees; agent commission |
| Notifications | `app/notifications` | templates, providers, observer, retry |
| Reconciliation | `app/reconciliation` | settlement file parsing, difference report |
| Messaging | `app/messaging` | event publisher and broker topology |

Design patterns: Adapter and Factory (`app/billers`), Strategy (`app/fees`), State (`app/payments/state.py`),
Chain of Responsibility (`app/payments/fraud.py`), Observer (`app/notifications/observer.py`),
Command (`app/billers/retry.py`).

Architecture decisions are in `docs/adr/`. Diagrams (PlantUML / Mermaid source) are in `docs/design/`.

## Try it

Create a customer, top up the wallet, and list billers (replace ids with the ones returned):

    curl -X POST localhost:8000/customers -H "Content-Type: application/json" -d '{...}'
    curl localhost:8000/billers
    curl localhost:8000/wallets/1/balance

See `/docs` for the exact request bodies of every endpoint.

### Make a biller fail on purpose

Each mock has a control endpoint:

    # ElectroCo answers after 12 seconds, so the payment becomes Unknown
    curl -X POST localhost:9001/_control -H "Content-Type: application/json" -d '{"delay_seconds": 12}'

    # AquaCo refuses the payment
    curl -X POST localhost:9002/_control -H "Content-Type: application/json" -d '{"refuse": true}'

## Configuration

Business values live in configuration, not in code. Environment variables (defaults in `docker-compose.yml`):

| Variable | Meaning | Default |
|----------|---------|---------|
| `DATABASE_URL` | PostgreSQL connection string | set by compose |
| `RABBITMQ_URL` | broker address | set by compose |
| `ELECTROCO_API_VERSION` | `1` or `2` (see change request) | `1` |
| `ELECTROCO_SECRET` | signing secret for ElectroCo v2 | `dev-electroco-secret` |
| `TOPUPNET_CALLBACK_SECRET` | signature for TopUpNet callbacks | `dev-secret` |
| `BILLER_TIMEOUT_SECONDS` | live biller timeout | `10` |
| `NOTIFICATION_MAX_RETRIES` | retries before "undelivered" | `3` |
| `NOTIFICATION_RETRY_DELAY_SECONDS` | delay between retries | `1` |

Put overrides in a `.env` file next to `docker-compose.yml`. The values above are development values only.

### Switch ElectroCo to API v2

    ELECTROCO_API_VERSION=2 docker compose up --build

Only `app/billers/electroco.py` and its mock changed. Details: `docs/change-request-electroco-v2.md`.

## Tests

    pip install -r requirements-dev.txt
    export DATABASE_URL=postgresql://paylink:paylink_dev@localhost:5432/paylink
    alembic upgrade head
    ruff check .
    pytest --cov=app --cov=workers --cov-fail-under=70

A PostgreSQL instance must be running (for example `docker compose up -d db`).
The pipeline fails when coverage drops below 70%.

## CI/CD

`.github/workflows/ci.yml` runs on every push and pull request:

1. `build-lint-test`: install, `ruff`, migrations, `pytest` with coverage, build the Docker image.
2. `compose-smoke-test`: start the full stack, check `/health` and `/docs`, send a payment event through
   RabbitMQ and wait for the notification.
3. `deploy` (only on `main`): `docker compose up -d --build --wait`, health check, automatic rollback to the
   previous commit if the health check fails.

Rollback by hand and the deployment comparison: `docs/deployment.md`.

## Repository structure

    app/            application code, one folder per module
    workers/        notifications and reconciliation workers
    alembic/        database migrations
    tests/          unit, integration and hard-case tests
    docs/
      requirements.md        requirements pack
      design/                diagrams (source files)
      adr/                   architecture decision records
      patterns/              design pattern notes
      change-request-electroco-v2.md
      deployment.md
      prompt-log.md          every AI prompt and our verdict

## Working rules

- Nobody pushes directly to `main`. Work on a branch and open a pull request.
- Another teammate reviews every pull request before merge.
- Every AI prompt is recorded in `docs/prompt-log.md`. We name the AI tool in the commit message when AI wrote
  more than half of a change.
