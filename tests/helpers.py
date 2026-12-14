import uuid

from sqlalchemy import text


def make_biller(db, prefix="Biller"):
    """Insert a biller with a unique name and return its id."""
    return db.execute(
        text("INSERT INTO billers (name) VALUES (:name) RETURNING biller_id"),
        {"name": f"{prefix}-{uuid.uuid4().hex[:8]}"},
    ).scalar_one()


class FakeOutcomePort:
    """Stands in for Payment Processing: remembers every reported outcome."""

    def __init__(self):
        self.calls = []

    def report_outcome(self, reference, result):
        self.calls.append((reference, result))
