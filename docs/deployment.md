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

## Options we compared

| Option | Good | Bad |
|--------|------|-----|
| 1. `docker compose` on the GitHub runner | No server to manage, free, the same compose file as local work | The runner is deleted after the job, so nothing stays running: it proves the deployment works but does not host the system |
| 2. `docker compose` on a self-hosted runner (a team laptop or a small server) | Same pipeline, the system stays running, simple rollback | Someone must keep the machine on and updated; a runner on a laptop is a security risk if the repository is public |
| 3. Cloud virtual machine, deploy over SSH | Always on, close to production | Needs an account, a server to patch, secrets for SSH, and costs money |
| 4. Managed platform (a PaaS that runs containers) | Little to operate, built-in rollbacks, managed database | Account and cost, less control, we would need a hosted RabbitMQ and PostgreSQL |
| 5. Kubernetes | Rolling updates and automatic rollback | Far too heavy for 4 students and one service |

## Our choice

Options 1 and 2 with the same workflow. By default the `deploy` job runs on a GitHub runner
(option 1), so the pipeline works for everyone with no setup. To deploy on a team laptop (option 2),
register a self-hosted runner and set the repository variable `DEPLOY_RUNNER=self-hosted`.

Why: the brief asks for a local deployment, the whole system already starts with one
`docker compose up`, and a simple script is easy to explain and to test. A cloud virtual machine or
a managed platform would be the next step for a real launch.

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