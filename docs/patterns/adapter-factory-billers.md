# Pattern note: Adapter and Factory (billers)

Owner: Jana. Code: `app/billers/`. Tests: `tests/test_electroco_adapter.py`, `tests/test_electroco_v2.py`,
`tests/test_aquaco_adapter.py`, `tests/test_topupnet_adapter.py`, `tests/test_biller_factory.py`.

## Problem

PayLink pays four billers that speak four different ways: ElectroCo (REST/JSON, fast), AquaCo (XML,
2 to 4 seconds, its own error codes), TopUpNet (JSON, answers "accepted" and calls back later) and NetCo
(a daily CSV file). Payment Processing must not know any of this. A new biller, or a new API version
(ElectroCo v2), must not change the rest of the system (hard case 8).

## Code before (what we did not write)

An illustration of the alternative we rejected. It was never committed:

    if biller == "electroco":
        response = requests.post(ELECTRO_URL, json={"reference": ref, "amount": str(amount)})
        ok = response.json()["status"] == "paid"
    elif biller == "aquaco":
        response = requests.post(AQUA_URL, data=f"<PaymentRequest>...")
        ok = "<Status>OK</Status>" in response.text
    elif biller == "topupnet":
        ...

Every new biller or API change would mean editing this function inside Payment Processing and
re-testing all the old billers.

We did not refactor existing code: the pattern was designed first, from the class diagram of Phase 1
(`docs/design/biller-integration-reconciliation-class.mmd`), so there is no committed "before" version.

## AI prompt and answer

The AI was asked to write the adapters from the class diagram and the biller descriptions of the brief
(2026-12-13 and 2026-12-14, see the prompt log). It proposed:

- one interface `BillerAdapter` with `inquire`, `pay` and `query_status`;
- one class per biller that hides the protocol and returns a `BillerResult` (`CONFIRMED`, `REFUSED`,
  `NO_ANSWER`, `ACCEPTED`);
- a `BillerAdapterFactory` that builds the adapter named in the configuration.

## Our critique of the AI answer

- Accepted: the interface, one class per biller, and a result type that says what the biller said and
  nothing more. The adapters never change a payment state; Payment Processing does that.
- Fixed: the first ElectroCo adapter caught only `httpx.TimeoutException`. A refused connection would
  crash, and an HTTP 500 looked like a refusal, which would release the hold on a bill that may have
  been paid. Now every transport error, an unreadable answer and any 5xx are `NO_ANSWER`.
- Fixed: `httpx` was only in `requirements-dev.txt`, so the Docker image would have failed to import the
  adapters. It is now in `requirements.txt`.
- Decision: ElectroCo v2 lives in the same file as v1, with one small codec class per version, and
  the version is chosen by configuration. A second adapter class would have needed a change in the
  factory or in the configuration code.
- Risk: `ADAPTER_TYPES` in `factory.py` is a global dictionary. The test for hard case 8 registers a
  fake biller and leaves it there.
- Risk: the timeout and 5xx handling is repeated in the three adapters. It could move to a base class;
  we kept the adapters independent because their formats differ.
- Risk: the adapters use the blocking `httpx.Client`. FastAPI runs sync endpoints in a thread pool,
  but we did not measure 100 payments per second against the mocks.

## Final code

`BillerAdapter`, `BillerResult`, `Outcome` in `base.py`; `ElectroCoAdapter`, `AquaCoAdapter`,
`TopUpNetAdapter`; `BillerAdapterFactory`, `register_adapter` and `load_config` in `factory.py`.
Adding a biller is one new adapter class (decorated with `@register_adapter("name")`) and one entry in the
configuration. `factory.py` does not change. The retries use a Command object, `RetryUnknownCommand`
in `retry.py`.

## Mapping to the repository

| Pattern  | Folder                                                      |
| -------- | ----------------------------------------------------------- |
| Adapter  | `app/billers/` (`electroco.py`, `aquaco.py`, `topupnet.py`) |
| Factory  | `app/billers/factory.py`, tests in `tests/test_biller_factory.py` |
| Command  | `app/billers/retry.py`, tests in `tests/test_retry_unknown.py` |
