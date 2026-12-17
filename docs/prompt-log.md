# Prompt Log

Rules: add a new entry for every AI prompt. Write only in your own section.
Be honest: rejected or fixed answers earn marks when you explain why.

## Member 1 - Radwa

### Entry 1

- **Date:** 2026-11-22
- **Author:** Radwa
- **Stage:** Requirements
- **Tool and model:** Claude
- **Prompt:**
  > Role: business analyst. Context: PayLink, wallet with available and held balance, ledger, limits and fee rules. Task: user stories for FR-1 to FR-7 and FR-16. Constraints: As a / I want / so that, 2 to 3 Given/When/Then criteria each, measurable, keep priorities, do not invent features. Output: Markdown, US-1, US-2, ...
- **Summary of answer:** 10 user stories with 30 acceptance criteria. Fee numbers and limits matched the brief.
- **Verdict:** Fixed: the prompt said "Do not invent features", but some acceptance criteria were not in the brief (for example, a customer sees only their own transactions, rejecting empty fields). I checked pages 7 to 9 of the brief and listed them in an "Assumptions" section.

### Entry 2

- **Date:** 2026-11-22
- **Author:** Radwa
- **Stage:** Requirements review
- **Tool and model:** Claude
- **Prompt:**
  > Review the user stories you wrote against the PayLink brief. List every acceptance criterion that is not directly stated in the brief or in the requirements I gave you, and mark each as "assumption". Do not add new stories.
- **Summary of answer:** The AI listed 11 of 30 acceptance criteria as assumptions.
- **Verdict:** Accepted: I checked the 11 items against the brief and agree. I added them to the "Assumptions" section of part-1.md and sent the open questions to the requirements lead.

### Entry 3

- **Date:** 2026-11-22
- **Author:** Radwa
- **Stage:** Design (ER diagram)
- **Tool and model:** Claude
- **Prompt:**
  > Review the US against the PayLink brief. Write a Mermaid Entity Relationship diagram for the App we built
- **Summary of answer:** The AI produced a table design with a separate "transactions" table next to "ledger_entries". The design also had no wallet for agents, and the ledger could not separate available from held balance.
- **Verdict:** Rejected: I did not accept the first design. I reviewed it and checked each point against the brief. The "transactions" table duplicated "ledger_entries", which breaks FR-5 (the ledger is the single source of truth for money). I removed it, and added top_ups, account_type and typed entry_type values (TOP_UP, HOLD, RELEASE, CHARGE, REFUND, COMMISSION).

### Entry 4

- **Date:** 2026-11-22
- **Author:** Radwa
- **Stage:** Design (class diagram)
- **Tool and model:** Claude (write the model name shown in the app)
- **Prompt:**
  > Write a Mermaid domain class diagram for the accounts, wallet, biller catalog and fee classes, using the same names as the ER diagram.
- **Summary of answer:** 9 classes and 3 enumerations. The wallet has no stored balance; getAvailableBalance() and getHeldBalance() compute it from ledger entries.
- **Verdict:** Accepted: I rendered it in mermaid.live and checked it against the ER diagram.

### Entry 5

- **Date:** 2026-12-11
- **Author:** Radwa
- **Stage:** Code (wallet ledger)
- **Tool and model:** Claude (write the model name shown in the app)
- **Prompt:**
  > Help me write the release function with TDD (test first).
- **Summary of answer:** The first `release` returned a RELEASE entry without checking the held balance.
- **Verdict:** Fixed: a release bigger than the held amount would make the held balance negative. We wrote a failing test first, then added the InsufficientHeld check. Same check added for charge.

### Entry 6

- **Date:** 2026-12-11
- **Author:** Radwa
- **Stage:** Pipeline (CI)
- **Tool and model:** Claude (write the model name shown in the app)
- **Prompt:**
  > The new wallet tests use PostgreSQL. Will the CI work?
- **Summary of answer:** The AI said the CI had no database and proposed a postgres service and an `alembic upgrade head` step.
- **Verdict:** Accepted after a mistake of mine: I pasted the workflow into docker-compose.yml instead of ci.yml. I found it with `git diff`, restored the compose file from main and fixed ci.yml. The pipeline is green.

### Entry 7

- **Date:** 2026-12-11
- **Author:** Radwa
- **Stage:** Code (endpoints)
- **Tool and model:** Claude (write the model name shown in the app)
- **Prompt:**
  > Write the accounts, wallet and biller catalog endpoints.
- **Summary of answer:** 10 FastAPI endpoints with raw SQL and tests, including the new-biller test for hard case 8.
- **Verdict:** Fixed: ruff found two unused imports because the include_router lines were missing in main.py. Also the endpoints were written together with their tests, not test first. We document that honestly: our TDD evidence is the ledger, the fees and the hold lock.

### Entry 9

- **Date:** 2026-12-11
- **Author:** Radwa
- **Stage:** Code (catalog, fees, commission)
- **Tool and model:** Claude (write the model name shown in the app)
- **Prompt:**
  > Read services and fees from the database, add seed data for the billers, and the agent commission.
- **Summary of answer:** A repository that builds the fee strategy from the fee_rules table, a seed script that can run twice, a fee quote endpoint and a commission function, with tests.
- **Verdict:** Accepted after running everything: ruff and 35 tests pass. Written together with the tests (not test first), so it is not counted in our TDD evidence. I also noticed my "part is finished" claim was wrong: the commission was missing from my part.

## Member 2 - Habiba

### Entry 1

- **Date:** 2026-11-24
- **Author:** Habiba
- **Stage:** Design clarification
- **Tool and model:** ChatGPT
- **Prompt (English translation):**
  > Does the PayLink assignment require us to write the diagrams in Mermaid?
- **Summary of answer:** The brief allows Mermaid or PlantUML and requires
  the diagram source files in `docs/design/`.
- **Verdict:** Accepted: I used Mermaid `.mmd` files to match the team's
  existing diagrams.

### Entry 2

- **Date:** 2026-11-24
- **Author:** Habiba
- **Stage:** Design (payment diagrams)
- **Tool and model:** ChatGPT
- **Prompt (English summary):**
  > Using the PayLink brief and the Part 2 payment scenarios, help me
  > prepare the payment state diagram and the pay-a-bill sequence diagram
  > in Mermaid.
- **Summary of answer:** ChatGPT drafted a state diagram for the payment
  lifecycle and a sequence diagram showing how the customer, PayLink,
  the wallet, and ElectroCo interact during a payment.
- **Verdict:** Accepted: I reviewed both Mermaid diagrams against the
  PayLink brief. I checked that a timeout moves the payment to `Unknown`
  with the funds still held, and that a confirmed failure moves from
  `Failed` to `Refunded` after the hold is released.

### Entry 3

- **Date:** 2026-11-24
- **Author:** Habiba
- **Stage:** Requirements and design review
- **Tool and model:** ChatGPT
- **Prompt (English summary):**
  > Review my Part 2 user stories and payment diagrams. Flag any
  > acceptance criteria or diagram steps that need clarification.
- **Summary of answer:** ChatGPT flagged that the concurrent duplicate
  request scenario in US-13 expected one hold and one biller call
  without specifying a valid payment and sufficient wallet funds.
  It also checked that a biller timeout leaves the funds held.
- **Verdict:** Fixed: I updated the second acceptance criterion in US-13
  to specify a valid request and sufficient available funds. The scenario
  now checks that two copies of the same valid request create one payment,
  one hold, and one request to the biller.

## Member 3 - Jana

## Entry 1

- **Date:** 2026-11-24
- **Author:** Jana
- **Stage:** Requirements (part-3.md: Biller Integration and Reconciliation)
- **Tool and model:** Claude (sonnet 5.5)
- **Prompt:**

> Role: senior requirements analyst. Context: I own the Biller Integration and Reconciliation modules of PayLink (brief attached; billers ElectroCo, AquaCo, TopUpNet, NetCo). Task: write user stories with Given/When/Then acceptance criteria, measurable non-functional requirements, and a list of ambiguities with a proposed decision for each. Constraints: use only the rules in the brief; respect the payment life cycle in section 2.5; use Must/Should/Could priorities. Output: markdown tables.

- **Summary of answer:** 13 Biller Integration stories, 7 Reconciliation stories, 6 NFRs and 5 ambiguities with decisions.
- **Verdict:** Fixed. (1) US-BI-4 made an AquaCo overpayment Rejected, but section 2.5 allows Rejected only for a failed fraud check or insufficient funds; changed to Failed. (2) NFR-RC-2 (100,000 rows in 60 s) was invented, because the brief gives no file size or time; replaced with a target the team can justify.

## Entry 2

- **Date:** 2026-11-24
- **Author:** Jana
- **Stage:** Design (sequence, state and class diagrams)
- **Tool and model:** Claude (sonnet 5.5)
- **Prompt:**

> Write Mermaid diagrams for PayLink: a sequence diagram for "pay a bill", a sequence diagram for "refund a failed payment", the payment state diagram, and a class diagram for Biller Integration and Reconciliation. Use only the transitions in section 2.5 of the brief and keep names consistent across the diagrams.

- **Summary of answer:** Four Mermaid files. Payment Processing orchestrates; an Unknown payment becomes Failed first and is only then refunded.
- **Verdict:** Accepted after checking: the state diagram matches the table in section 2.5. Rendering result: (fill in after trying mermaid.live).

## Entry 3

- **Date:** 2026-11-24
- **Author:** Jana
- **Stage:** Design (use-case and ER diagrams)
- **Tool and model:** Claude (sonnet 5.5)
- **Prompt:**

> Write a Mermaid use-case diagram (as a flowchart) and a Mermaid ER diagram for Biller Integration and Reconciliation only. Actors: Customer, Support Employee, Admin, Scheduler, Biller. Tables I own: settlement file, settlement row, reconciliation report, reconciliation difference, callback log, retry attempt; show payment and biller as id-only stubs. Money columns must be exact decimals. Do not add states or tables outside my modules.

- **Summary of answer:** 12 use cases in two boundaries; 8 entities (6 owned, 2 stubs) with nullable payment links for references PayLink does not know.
  Verdict: Pending: render both in mermaid.live, compare the stubs with Radwa's and Habiba's tables, then write Accepted or Fixed here with the reason.

  ### Entry 4

- **Date:** 2026-12-13
- **Author:** Jana
- **Stage:** Code (ElectroCo adapter, TDD)
- **Tool and model:** Claude (sonnet 5.5)
- **Prompt:**
  > Role: Senior Python Backend Engineer and Test-Driven Development (TDD) mentor. Context: I am responsible for the Biller Integration module of PayLink. The ElectroCo integration is the first biller adapter to be implemented. Task: Establish the project structure, starting with a failing test for hard case 2. Then define a common BillerAdapter interface, implement the ElectroCo adapter, create a mock ElectroCo server for testing, and prepare database migration 0003 containing the six tables owned by my module. Constraints: Follow TDD by writing tests before implementation; maintain consistency with the existing project architecture; use only the requirements established in the brief; clearly identify assumptions about API endpoints or external integration details not specified in the brief. Expected Output: Project structure, failing test, adapter interface, ElectroCo implementation, mock server, database migration, and test execution results.
- **Summary of answer:** A failing test first (ModuleNotFoundError), then the `BillerAdapter` interface, the ElectroCo adapter, an ElectroCo mock server and the migration `0003` with my 6 tables. 3 tests passed on my machine.
- **Verdict:** Accepted with limits: the tests use a fake transport, so they do not prove a real timeout. The adapter only caught `TimeoutException`; see Entry 5. The API paths (`/bills`, `/payments`) are the AI's choice, not from the brief.

### Entry 5

- **Date:** 2026-12-14
- **Author:** Jana
- **Stage:** Code (AquaCo, TopUpNet, callbacks, retries, reconciliation)
- **Tool and model:** Claude (sonnet 5.5)
- **Prompt:**
  > Role: Senior Backend Engineer specializing in payment integrations, API development, and test-driven development. Context: I am responsible for the Biller Integration and Reconciliation modules of PayLink. The ElectroCo adapter and initial database migration have already been implemented. Task: Continue the implementation by developing the AquaCo and TopUpNet adapters using the existing BillerAdapter interface; implementing a callback endpoint with signature verification; introducing retry intervals of 1, 5, and 15 minutes; implementing the adapter factory; developing settlement-file reconciliation to compare biller records with PayLink payments and identify discrepancies; and implementing the six required API endpoints. Constraints: Follow TDD and write tests before implementation; maintain consistency with the existing ElectroCo adapter and project architecture; respect the payment lifecycle and permitted transitions in section 2.5 of the brief; handle transport failures, HTTP errors, duplicate callbacks, and retry scenarios safely; do not introduce unsupported business rules or payment state transitions. Expected Output: AquaCo and TopUpNet adapters, callback handling, retry mechanism, adapter factory, reconciliation implementation, API endpoints, and test suite with execution results.
- **Summary of answer:** AquaCo and TopUpNet adapters, the callback endpoint with a signature check, the retries after 1, 5 and 15 minutes, the factory, the settlement-file reconciliation and 6 endpoints, with tests written first. 94 tests passed.
- **Verdict:** Fixed: (1) the first ElectroCo adapter caught only `TimeoutException`, so a refused connection crashed and an HTTP 500 looked like a refusal (a possible refund of a paid bill); now every transport error and every 5xx is `NO_ANSWER`, with tests. (2) The Phase 1 ER had no `reference` column in `callback_logs`, so a duplicate callback could not be found; I added it and a database rule for one valid first callback per reference. (3) `httpx` was only in `requirements-dev.txt` and the Docker image would not start; I added it to `requirements.txt`. Eight tests failed with 404 until I added the two router lines to `app/main.py` myself.

### Entry 6

- **Date:** 2026-12-15
- **Author:** Jana
- **Stage:** Pipeline (CI)
- **Tool and model:** Claude (sonnet 5.5)
- **Prompt:**
  > Role: Senior DevOps and Python Backend Engineer. Context: My PayLink pull request is failing during the CI dependency installation stage. The pipeline reports the following error: pip: "Invalid requirement: 'httpx==0.27.*.'". The application uses httpx for HTTP communication with external billers, and the dependency was recently added manually to requirements.txt. Task: Investigate the dependency installation failure, identify its root cause, and provide the minimal correction required to make the CI pipeline install dependencies successfully. Constraints: Focus on the actual error reported by pip; verify that the dependency declaration follows valid Python package requirement syntax; consider the difference between locally installed packages and explicitly declared project dependencies; avoid unnecessary dependency or configuration changes. Expected Output: Root-cause analysis, corrected dependency declaration, and verification steps to confirm that CI can install dependencies and execute the tests successfully.
- **Summary of answer:** The AI found a stray dot at the end of the line in `requirements.txt`, which stops `pip install` before the tests start. The tests had passed on my machine only because `httpx` was already installed.
- **Verdict:** Accepted: the dot was my typing mistake when I added the line by hand. I removed it, the CI turned green (commit 6142b21).

### Entry 7

- **Date:** 2026-12-17
- **Author:** Jana
- **Stage:** Code (ElectroCo API v2, change request)
- **Tool and model:** Claude (sonnet 5.5)
- **Prompt:**
  > Role: Senior Backend Engineer specializing in third-party API integrations, secure communication, and test-driven development. Context: I am responsible for the ElectroCo integration within PayLink. The existing ElectroCo adapter and mock server are already implemented. A new ElectroCo API v2 change request requires modifications to the integration contract, including renamed response fields, monetary values represented in piasters, and HMAC-signed requests. Task: Update the existing ElectroCo adapter to support the proposed API v2 contract. Implement the required request and response changes, introduce HMAC-based request signing, and extend the mock server to simulate the updated API behavior. Constraints: Follow TDD by writing tests before implementation; preserve the existing adapter interface and avoid unnecessary changes to unrelated modules; maintain consistency with the project architecture; clearly distinguish requirements explicitly provided by the change request from assumptions introduced during implementation; do not present an assumed API contract or signature scheme as an officially documented ElectroCo specification; verify that existing functionality is not broken. Expected Output: Updated ElectroCo adapter, HMAC request-signing implementation, extended mock server, comprehensive adapter tests, and test execution results.
- **Summary of answer:** ElectroCo v2 (renamed fields, piasters, HMAC-signed requests) written tests first in `app/billers/electroco.py`, and the mock extended. 16 new adapter tests and 4 mock tests.
- **Verdict:** Accepted with a risk: only four files changed (checked by copying the old repository, adding those four files and running all tests: 224 passed). The v2 contract and signature scheme are the AI's invention, because the brief gives only the general change; if the instructors publish a contract, it must replace ours.

### Entry 8

- **Date:** 2026-12-17
- **Author:** Jana
- **Stage:** Code (event-driven reconciliation and retries)
- **Tool and model:** Claude (sonnet 5.5)
- **Prompt:**
  > Role: Senior Backend Engineer specializing in event-driven architecture, asynchronous processing, message brokers, and distributed payment systems. Context: PayLink already contains the Biller Integration and Reconciliation modules, including biller adapters, callback handling, retry mechanisms, and settlement reconciliation. The next development stage requires integrating these components through an event-driven architecture using RabbitMQ. Task: Implement an event-driven reconciliation and retry workflow by developing a reconciliation-worker that consumes payment.unknown events and coordinates retries; implementing a biller.outcome event to communicate biller results to Payment Processing; configuring the RabbitMQ queues and exchanges required for communication; updating docker-compose.yml to include the reconciliation worker and mock biller services; creating Architecture Decision Records (ADRs) to document architectural decisions; and documenting the applied design patterns and their roles. Constraints: Follow the existing PayLink architecture and payment lifecycle defined in section 2.5 of the brief; ensure reliable message handling and proper queue declaration before message consumption or publication; validate incoming events and reject malformed messages rather than silently acknowledging them; ensure that the payment.unknown event contains the required reference and biller_code fields; use payments.biller-outcomes as the agreed outcome queue name, subject to coordination with Payment Processing; preserve clear module boundaries and avoid unsupported payment state transitions; include automated tests for message consumption, event validation, retry scheduling, and outcome publishing. Expected Output: Event-driven reconciliation worker, RabbitMQ configuration, event contracts, Docker Compose updates, automated tests, Architecture Decision Records, and design-pattern documentation.
- **Summary of answer:** A `reconciliation-worker` that consumes `payment.unknown` and plans the retries, a `biller.outcome` event for Payment Processing, the mock billers and the worker in `docker-compose.yml`, two ADRs, a pattern note and this report.
- **Verdict:** Fixed: a test with a real RabbitMQ showed that the outcome queue was created only at the first publish, so a consumer that started earlier got "no queue"; the worker now declares it at start. A unit test showed that an event without `event_type` was silently acknowledged; it is now rejected. Accepted, but needs agreement: Payment Processing must put `reference` and `biller_code` in the `payment.unknown` event and read the queue `payments.biller-outcomes`.


## Member 4 - Nourhan

### Entry 1

- **Date:** 2026-11-24
- **Author:** Nourhan
- **Stage:** Requirements
- **Tool and model:** Claude
- **Prompt:**
  > Role: business analyst. Context: PayLink bill-payment backend; my part covers notifications, support and administration (FR-20 to FR-25 and FR-28 in the brief). Task: write user stories for these requirements. Constraints: "As a / I want / so that" format; 2 to 4 Given/When/Then acceptance criteria per story, including failure cases; keep the Must/Should/Could priorities of the brief; do not add features that are not in the brief. Output: Markdown grouped by FR, with IDs of the form `US-<FR>-<letter>`.
- **Summary of answer:** 13 user stories grouped by FR, each with 2 to 4 acceptance criteria, covering the notification retry rule and the audit log rules.
- **Verdict:** Fixed. I checked the stories against FR-20 to FR-25 and FR-28 in the brief. Some criteria added rules that the brief does not state (audit records are append only, only admins can read the audit log, an edited fee does not change payments that already exist). I did not keep them as requirements: I moved them to the "Questions and decisions" table in part-4.md and recorded them as my decisions.

### Entry 2

- **Date:** 2026-11-24
- **Author:** Nourhan
- **Stage:** Design (use-case diagram)
- **Tool and model:** Claude
- **Prompt:**
  > Role: software architect. Context: PayLink with these actors: customer, agent, support employee, admin, biller, SMS/push provider and scheduler. Task: draw one use-case diagram for the whole system. Constraints: PlantUML; one package per module; FR numbers in the use-case labels; use include and extend only where a real dependency exists. Output: the .puml source only.
- **Summary of answer:** A diagram with 7 actors and about 25 use cases that renders without errors.
- **Verdict:** Fixed. The first layout had many crossing associations. I rejected the top-to-bottom layout because the picture was cut off at the right edge, and I kept left-to-right with the support, admin and biller actors on the right side. I then reviewed the content of the diagram separately (Entry 4).

### Entry 3

- **Date:** 2026-11-24
- **Author:** Nourhan
- **Stage:** DevOps foundation
- **Tool and model:** Claude
- **Prompt:**
  > Role: DevOps engineer. Context: Python FastAPI application with a PostgreSQL database, built with GitHub Actions. Task: create a Dockerfile, a docker-compose.yml and a CI workflow for an empty application that exposes /health. Constraints: the system starts with `docker compose up`; the application waits for the database; the CI runs lint and tests with coverage, builds the image and checks /health; no secrets are stored in the repository. Output: the files only.
- **Summary of answer:** A Dockerfile, a compose file with a database health check, and a CI workflow with two jobs. Lint and the test passed in the AI's environment.
- **Verdict:** Fixed. I noticed that the compose file had no health check for the application, while the CI uses `docker compose up --wait`, so it could report success before the application was ready; I asked for a health check on /health. I ran `docker compose up` on my machine: both images were built, the database became healthy and /health returned `{"status":"ok"}`.

### Entry 4

- **Date:** 2026-11-24
- **Author:** Nourhan
- **Stage:** Design review (use-case diagram)
- **Tool and model:** Claude Sonnet 5.5
- **Prompt:**
  > Role: senior software architect reviewing a student use-case diagram. Context: PayLink bill-payment backend; the diagram is the attached PlantUML file (use-case.puml) and the project brief is attached. A set of review notes on the diagram follows in full. Task: check each comment of the review against the brief and state which changes the diagram really needs. Constraints: judge each comment separately; say clearly when a comment is wrong or unnecessary; do not add a use case only because a requirement exists. Output: one line per comment (correct / wrong / optional), the reason taken from the brief, and the exact change to the .puml file.
- **Summary of answer:** The AI checked each comment against the brief and the .puml file. It agreed with most of them: remove the Agent-Customer generalization, rename FR-25 to "Record audit log entry", add the Fees & Commissions and Biller Integration packages, split Hold and Release, and add the audit record to the agent commission. It rejected adding the ledger (FR-5) and the payment life cycle (FR-11) as use cases, because they are internal functions that belong in the ER and state diagrams. It also found that an extend arrow pointed in the wrong direction, although the review had called that relation correct.
- **Verdict:** Fixed. I did not accept the first diagram as it was. I checked each comment against the brief and decided as follows. Accepted: (1) Agent must not be a specialization of Customer, because the brief does not say that; (2) FR-25 means recording every money movement and admin action, so I replaced "View audit log" with "Record audit log entry"; (3) the extend arrow must point from Retry to Send; (4) Hold and Release are separate use cases, because Release only happens when a payment fails; (5) Request refund moves no money, so it has no audit include, while the agent commission does move money and now has one. Rejected: adding the ledger (FR-5) and the payment life cycle (FR-11) as use cases, because they are internal functions and belong in the ER and state diagrams.

### Entry 5

- **Date:** 2026-11-24
- **Author:** Nourhan
- **Stage:** DevOps (CI)
- **Tool and model:** Claude
- **Prompt:**
  > Role: DevOps engineer. Context: the GitHub Actions workflow of PayLink (FastAPI, pytest, ruff, Docker) failed after my push: "CI / build-lint-test (push), failing after 13s" (a screenshot of the failed check was attached). The same code passed on my machine. Task: find the cause of the failure and fix it. Constraints: verify the fix with the package versions that the workflow installs; change as few files as possible. Output: the cause in one sentence and the corrected file.
- **Summary of answer:** The AI reproduced the error locally. Running `pytest` by name does not add the project folder to the import path, so the test failed with `No module named 'app'`.
- **Verdict:** Fixed. The pipeline failed on GitHub (job build-lint-test, 13 s) although the same code passed on my machine, so I checked the failed run and sent it to the AI. The cause was that `pytest` run by name does not add the project folder to the import path, while the AI had tested with `python -m pytest`. I applied the fix `pythonpath = ["."]` in pyproject.toml, pushed it, and confirmed that the pipeline passed.

### Entry 6

- **Date:** 2026-12-12
- **Author:** Nourhan
- **Stage:** Code (message broker)
- **Tool and model:** ChatGPT (GPT-6)
- **Prompt:**
  > Act as a backend engineer. Review my RabbitMQ implementation in `topology.py` and `publisher.py`, along with `docker-compose.yml`. Verify the exchange and queue configuration, improve message publishing reliability, and ensure the notifications worker is properly integrated.
- **Summary of answer:** The AI reviewed the broker configuration, improved publisher reliability, and added RabbitMQ and the notifications worker to Docker Compose.
- **Verdict:** Fixed: the worker was not copied into the Docker image, migrations were not applied, and `payment.unknown` was rejected. I corrected these issues.

### Entry 7

- **Date:** 2026-12-12
- **Author:** Nourhan
- **Stage:** Code and testing (migration and API)
- **Tool and model:** ChatGPT (GPT-6)
- **Prompt:**
  > Act as a backend engineer. Review my notifications database migration, worker logs, and FastAPI entry point. Verify the database setup and RabbitMQ connection, and identify any missing API integration.
- **Summary of answer:** The AI confirmed the notifications table and worker connection, and identified the missing notifications router.
- **Verdict:** Accepted: I verified the table and worker logs, added the missing router, and rebuilt the application.

### Entry 8

- **Date:** 2026-12-12
- **Author:** Nourhan
- **Stage:** Pipeline (Docker and RabbitMQ)
- **Tool and model:** ChatGPT (GPT-6)
- **Prompt:**
  > Act as a DevOps engineer. Review my Docker Compose configuration and troubleshoot the RabbitMQ health check and container startup error. Identify whether the issue is caused by the project configuration or Docker Desktop.
- **Summary of answer:** The AI identified an unsaved health-check change and suggested updated timeout and retry settings. It also identified a Docker Desktop issue.
- **Verdict:** Accepted: I saved and verified the health-check settings using `docker compose config` and preserved the database volume.

### Entry 9

- **Date:** 2026-12-12
- **Author:** Nourhan
- **Stage:** Integration review (notifications and payments)
- **Tool and model:** ChatGPT (GPT-6)
- **Prompt:**
  > Act as a backend integration reviewer. Inspect my wallet router and search for calls to `publish_payment_event`. Determine whether payment events are properly connected to the notifications message broker and identify any missing integration steps.
- **Summary of answer:** The AI found that the publishing function was defined but never called, and that the wallet router had no payment endpoint.
- **Verdict:** Accepted: I confirmed the findings and avoided modifying another member's module. Payment Processing still needs to publish the required events.

### Entry 10

- **Date:** 2026-12-12
- **Author:** Nourhan
- **Stage:** Testing (database connection)
- **Tool and model:** ChatGPT (GPT-6)
- **Prompt:**
  > Act as a database engineer. Analyze my PostgreSQL connection outputs from Docker and Windows to identify the cause of the password-authentication failure. Suggest the safest fix without deleting existing database data.
- **Summary of answer:** The AI identified a difference between database access inside Docker and from Windows and suggested resetting the database user's password.
- **Verdict:** Accepted: I changed the password without deleting the database or its volume.