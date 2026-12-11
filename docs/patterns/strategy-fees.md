# Pattern note: Strategy (fees)

Owner: Radwa. Code: `app/fees/strategies.py`. Tests: `tests/test_fees.py`.

## Problem

PayLink has four fee rules: fixed (2.50 EGP), percentage (1.5%, minimum 1 EGP), tiered (2 EGP up to 200 EGP, 4 EGP above) and a promotion that makes the fee 0 for one biller between two dates. A new biller can come with a new rule.

## Code before (what we did not write)

A single function with an if/elif chain on the fee type:

    if fee_type == "FIXED": ...
    elif fee_type == "PERCENTAGE": ...
    elif fee_type == "TIERED": ...

Every new rule would mean editing this function and re-testing all the old rules.

## AI prompt and answer

The AI was asked to build the fee rules from the business rules in the brief. It proposed one class per rule with the same method `fee(amount)`, and a function `calculate_fee` that applies the promotion first and then asks the chosen strategy.

## Our critique of the AI answer

- Accepted: one class per rule, and the promotion checked before the strategy.
- Fixed: rounding. Our tests show that 1.5% of 1001.00 EGP is exactly 15.015, and the code rounds half up to 15.02 with Decimal, never float.
- Fixed: the promotion end date is included in the promotion (decision in our questions list).
- Risk: the strategy objects are created in the code. Reading them from the `fee_rules` table is not done yet.

## Final code

`FixedFee`, `PercentageFee`, `TieredFee`, `Promotion` and `calculate_fee` in `app/fees/strategies.py`. A new rule is a new class, and `calculate_fee` does not change.

## Mapping to the repository

| Pattern  | Folder                                     |
| -------- | ------------------------------------------ |
| Strategy | `app/fees/`, tests in `tests/test_fees.py` |
