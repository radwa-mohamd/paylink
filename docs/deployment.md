# Deployment: how PayLink is deployed and why

The brief asks for a pipeline that deploys on every push to `main`, with a rollback, and for a
comparison of deployment options. This page covers both.

## What our pipeline does

The workflow is `.github/workflows/ci.yml`. Jobs run in this order:

1. `build-lint-test`: install packages, run `ruff`, create the tables with `alembic upgrade head`,
   run `pytest` with coverage (the build fails below 70%), build the Docker image.
2. `compose-smoke-test`: start the whole stack with `docker compose`, check `/health` and `/docs`,
   publish a payment event through RabbitMQ, and wait until the notification is `SENT`.
3. `deploy` (only on a push to `main`, only if the smoke test passed):
   - `docker compose up -d --build --wait` starts the new version and waits for the health checks.
   - `curl --fail` calls `/health` with retries.
   - If this step fails, the rollback step checks out the commit that was on `main` before the push
     (`github.event.before`), starts that version, checks `/health` again, and marks the run as
     failed so that the team notices.

The container starts with `alembic upgrade head`, so the tables are created or updated before the
API accepts requests.

## Deployment comparison: local, virtual machine, managed containers

We compare what we run today (the whole stack with `docker compose` on a team laptop or a runner) with two
cloud options. The stack has 9 containers: the app, three workers, PostgreSQL, RabbitMQ and three mock billers.
In a real launch the mock billers would disappear and the real billers would be called over the internet.

| | A. Local (`docker compose` on a laptop, self-hosted runner) | B. Cloud virtual machine (compose over SSH) | C. Managed container service (app and workers as containers, managed PostgreSQL and broker) |
|--|--|--|--|
| **Cost** | Almost zero: the laptop we already own and electricity. | Low and fixed: one small VM, roughly 10 to 40 USD per month for 2 to 4 vCPU. Backups cost extra. | Higher and variable: containers billed by use, plus a managed database and broker, roughly 80 to 300 USD per month for a small production setup. |
| **Scaling** | None. One machine; a busy day can only be handled by a bigger laptop. We can run more worker containers with `docker compose up --scale`, but they share the same CPU and memory. | Vertical (a bigger VM) and manual horizontal (a second VM and a load balancer, which we would set up ourselves). | Horizontal and mostly automatic: more app and worker containers when the load grows, the database and broker scale on their own. Best fit for the busiest day of the month. |
| **Risk** | Highest. The machine is a single point of failure (sleep, power cut, Wi-Fi). No backups unless we make them. Anyone with access to the laptop sees the secrets. A self-hosted runner on a laptop is also a security risk. | Medium. One VM is still a single point of failure and we must patch the operating system and secure SSH. Secrets are stored in files or in the CI settings. | Lowest operational risk: health checks, restarts and rolling updates are built in, and the platform can store secrets and take database backups. New risks are vendor lock-in, a surprise bill, and the time the team needs to learn the platform. |
| **Rollback** | `git checkout` and `docker compose up` (our current script). Database migrations are not undone. | Same script over SSH. | Redeploy the previous image tag; many platforms keep it for us. |
| **Good for** | Development, the demo and the course. | A first real launch with a small load. | Real traffic, a regulated money system, and the busiest days. |

Costs are rough estimates for planning and depend on the provider, the region and the size. Check them with the
provider's price calculator before deciding.

**What this means for PayLink.** PayLink holds customers' money, so the system must stay up, must not lose data
and must handle peak load. Option A cannot promise any of this, which is acceptable for a university project but
not for a launch. Option B is the cheapest honest step to production, but it has no automatic scaling or failover.
Option C costs more, but it matches the quality goals of the brief (availability and resilience) best.
Because the workers and the app already run as separate containers that talk through RabbitMQ, moving from A to B
or C needs no code change: only the image registry, the secrets, and a managed PostgreSQL and broker.

## Our choice

For this project we use option A with the same workflow. By default the `deploy` job runs on a GitHub runner,
so the pipeline works for everyone with no setup. To keep the stack running on a team laptop (self-hosted runner),
register a self-hosted runner and set the repository variable `DEPLOY_RUNNER=self-hosted`.

Why: the brief asks for a local deployment, the whole system already starts with one
`docker compose up`, and a simple script is easy to explain and to test. A cloud virtual machine (B) would be the first step for a real launch, and a managed container service (C)
the target for real traffic, as the comparison above shows.

## Rollback: what it does and what it does not do

- It returns the code and the containers to the previous commit, and it checks `/health`.
- It does **not** undo database migrations. `alembic upgrade head` only goes forward. If a new
  migration changed a table, the old code runs on the new schema. For that reason every migration
  should be additive (new tables or new nullable columns) so that the previous version still works.
- The rollback only helps if the previous version was healthy. If `main` was already broken, the
  rollback also fails, and the run says so.

## How to roll back by hand

    git checkout <previous-commit>
    docker compose up -d --build --wait
    curl http://localhost:8000/health