import csv
import io
from decimal import Decimal, InvalidOperation

from app.reconciliation.models import SettlementRow

HEADER = ["reference", "amount", "status"]


class SettlementFileError(Exception):
    pass


def parse_settlement_csv(text: str) -> list[SettlementRow]:
    """Read a settlement file: a CSV with the columns reference, amount, status."""
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if header is None or [h.strip().lower() for h in header] != HEADER:
        raise SettlementFileError("header must be: reference,amount,status")

    rows, seen = [], set()
    for line_number, fields in enumerate(reader, start=2):
        if not any(field.strip() for field in fields):
            continue  # blank line
        if len(fields) != 3:
            raise SettlementFileError(f"line {line_number}: expected 3 columns")
        reference, raw_amount, status = (field.strip() for field in fields)
        if not reference:
            raise SettlementFileError(f"line {line_number}: empty reference")
        if reference in seen:
            raise SettlementFileError(f"line {line_number}: reference {reference} appears twice")
        seen.add(reference)
        rows.append(SettlementRow(reference, _amount(raw_amount, line_number), status.upper()))
    return rows


def _amount(raw: str, line_number: int) -> Decimal:
    try:
        amount = Decimal(raw)
    except InvalidOperation:
        raise SettlementFileError(f"line {line_number}: amount is not a number") from None
    if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:
        raise SettlementFileError(f"line {line_number}: amount must be positive with 2 decimals")
    return amount
