# Change request: ElectroCo API v2

ElectroCo announces a new API version: field names change, amounts move from pounds to piasters, and
every request must be signed. The architecture must absorb this by changing only the ElectroCo integration.

## What v2 means in our code

The instructors gave no v2 contract, so the names and the signature scheme below are our own choice.
If the instructors publish one, only `app/billers/electroco.py` and its mock must follow it.

| | v1 | v2 |
|--|----|----|
| Pay | `POST /payments` `{"reference", "amount": "350.00"}` | `POST /v2/payments` `{"transaction_ref", "amount_piasters": 35000}` |
| Answer | `{"status": "paid", "id"}` | `{"result": "SUCCESS", "transaction_id"}` |
| Error | `{"error"}` | `{"error_code"}`, HTTP 401 for a bad signature |
| Signature | none | headers `x-timestamp` and `x-signature` = HMAC-SHA256 of `timestamp`, method, path with query and body |

Money is never rounded: an amount that is not a whole number of piasters raises an error.

## Exactly which files changed

| File | Why |
|------|-----|
| `app/billers/electroco.py` | v1 and v2 codecs, signing, piasters |
| `app/mocks/electroco.py` | the mock serves `/v2/...` and checks the signature |
| `tests/test_electroco_v2.py` | 16 tests for v2 |
| `tests/test_electroco_mock.py` | 4 tests for the mock |
| `docker-compose.yml` (configuration only) | two variables: `ELECTROCO_API_VERSION` and `ELECTROCO_SECRET` |

To switch: set `ELECTROCO_API_VERSION=2` and `ELECTROCO_SECRET=...`. The default stays v1.

## Proof that the other modules did not change

We copied the repository as it was before the change, added only the four files above, and ran everything:

- the files that differ from the original are the four files above and nothing else;
- all other modules are byte for byte the same: `app/wallet`, `app/catalog`, `app/fees`, `app/payments`,
  `app/notifications`, `app/messaging`, `app/reconciliation`, `workers`, `alembic`, `app/main.py`, and in
  `app/billers/` the files `factory.py`, `base.py`, `retry.py`, `callbacks.py`, `router.py`, `aquaco.py`,
  `topupnet.py`;
- the 204 tests that existed before still pass, together with the 20 new ones (224 in total);
- `test_v1_and_v2_give_the_same_answer_through_the_same_interface` shows both versions answer the same way;
- `test_the_version_is_switched_by_configuration_alone` shows the factory builds v2 from the environment.

We also ran the v2 adapter against the running mock over real HTTP: pay, status, a wrong secret
(`ELECTROCO_AUTH_FAILED`), and a slow answer (`NO_ANSWER` after the timeout).

To check it on the real history, run `git diff --stat <commit before>..<commit of the change>` on the commit
that contains only these files.
