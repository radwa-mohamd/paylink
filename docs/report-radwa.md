# Report section: Accounts, Wallet, Biller Catalog and Fees (Radwa)

## What I built

- Database connection (SQLAlchemy) and the first Alembic migration (9 tables).
- Ledger: balances are computed from entries, never stored. Entry types: TOP_UP, HOLD, RELEASE, CHARGE, REFUND, COMMISSION.
- Wallet operations: hold (rejected when funds are not enough), release, charge, refund, with a row lock (FOR UPDATE) so two simultaneous holds cannot overdraw.
- Fees: Strategy pattern (fixed, percentage, tiered) plus the promotion rule.
- 10 REST endpoints: register, upgrade, balance, transactions, top-up, list billers, add/edit biller, add/edit service.
- Agent commission: 40% of the service fee (`app/fees/commission.py`).
- Fees and services are read from the database (`app/catalog/repository.py`), with seed data for 4 billers (`app/catalog/seed.py`) and a fee quote endpoint (`GET /services/{id}/fee`).

## Tests

- 35 automated tests, all passing in CI.
- TDD evidence (failing test first, then code, then refactor): ledger balances, fees, hold with row lock.
- Hard case 4 (two simultaneous payments, balance covers one): `tests/test_hold_concurrency.py`.
- Hard case 8 (new biller added with data only): `test_new_biller_appears_in_the_catalog_without_changing_other_modules`.

## Design decisions

- Amounts use Decimal and NUMERIC(12,2), never float.
- Fee promotion dates are inclusive. Percentage fees round half up to 2 places.
- Admin endpoints have no login yet (not implemented).

## Lessons about AI

- Helped: fast first versions, ER diagram review, finding that the CI had no database.
- Failed or needed fixing: a duplicate transactions table in my first ER design, release without a held-balance check, missing imports, and my own wrong-file paste that I found with git diff.
