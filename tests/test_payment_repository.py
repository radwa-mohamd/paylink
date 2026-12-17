from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.payments import repository
from app.payments.models import PaymentState
from app.payments.state import InvalidStateTransition


def _build_sqlite_engine_with_migrations():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(dbapi_conn, _):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    script_dir = ScriptDirectory.from_config(Config("alembic.ini"))
    revisions = list(reversed(list(script_dir.walk_revisions("base", "head"))))

    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            for rev in revisions:
                rev.module.upgrade()

    return engine


@pytest.fixture
def repo_db():
    engine = _build_sqlite_engine_with_migrations()
    with Session(engine) as session:
        yield session
    engine.dispose()


def _seed_prerequisites(db: Session) -> dict[str, int]:
    customer_id = db.execute(
        text(
            "INSERT INTO customers (name, phone, password_hash, account_type, "
            "verification_level, status) "
            "VALUES ('Sara', '01000000001', 'hash', 'CUSTOMER', 'BASIC', 'ACTIVE') "
            "RETURNING customer_id"
        )
    ).scalar_one()
    other_customer_id = db.execute(
        text(
            "INSERT INTO customers (name, phone, password_hash, account_type, "
            "verification_level, status) "
            "VALUES ('Omar', '01000000002', 'hash', 'CUSTOMER', 'VERIFIED', 'ACTIVE') "
            "RETURNING customer_id"
        )
    ).scalar_one()
    agent_id = db.execute(
        text(
            "INSERT INTO customers (name, phone, password_hash, account_type, "
            "verification_level, status) "
            "VALUES ('Agent Ali', '01000000003', 'hash', 'AGENT', 'VERIFIED', 'ACTIVE') "
            "RETURNING customer_id"
        )
    ).scalar_one()
    wallet_id = db.execute(
        text("INSERT INTO wallets (customer_id) VALUES (:c) RETURNING wallet_id"),
        {"c": customer_id},
    ).scalar_one()
    other_wallet_id = db.execute(
        text("INSERT INTO wallets (customer_id) VALUES (:c) RETURNING wallet_id"),
        {"c": other_customer_id},
    ).scalar_one()
    biller_id = db.execute(
        text("INSERT INTO billers (name) VALUES ('ElectroCo') RETURNING biller_id")
    ).scalar_one()
    other_biller_id = db.execute(
        text("INSERT INTO billers (name) VALUES ('AquaCo') RETURNING biller_id")
    ).scalar_one()
    service_id = db.execute(
        text(
            "INSERT INTO services (biller_id, name, min_amount, max_amount) "
            "VALUES (:b, 'Electricity', 5.00, 10000.00) RETURNING service_id"
        ),
        {"b": biller_id},
    ).scalar_one()
    other_service_id = db.execute(
        text(
            "INSERT INTO services (biller_id, name, min_amount, max_amount) "
            "VALUES (:b, 'Water', 5.00, 10000.00) RETURNING service_id"
        ),
        {"b": other_biller_id},
    ).scalar_one()
    db.flush()
    return {
        "customer_id": customer_id,
        "other_customer_id": other_customer_id,
        "agent_id": agent_id,
        "wallet_id": wallet_id,
        "other_wallet_id": other_wallet_id,
        "biller_id": biller_id,
        "other_biller_id": other_biller_id,
        "service_id": service_id,
        "other_service_id": other_service_id,
    }


def test_alembic_chain_has_single_head_0006_and_clean_downgrade():
    script_dir = ScriptDirectory.from_config(Config("alembic.ini"))
    assert script_dir.get_heads() == ["0006"]
    revisions = [rev.revision for rev in reversed(list(script_dir.walk_revisions("base", "head")))]
    assert revisions == ["0001", "0003", "0004", "0005", "0006"]

    rev_0006 = script_dir.get_revision("0006")
    assert rev_0006.down_revision == "0005"

    engine = _build_sqlite_engine_with_migrations()
    assert set(inspect(engine).get_table_names()) >= {
        "payments",
        "payment_state_history",
        "account_blocks",
        "audit_logs",
    }

    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            rev_0006.module.downgrade()
            assert "payments" not in inspect(conn).get_table_names()
            assert "ledger_entries" in inspect(conn).get_table_names()
            rev_0006.module.upgrade()
            assert set(inspect(conn).get_table_names()) >= {
                "payments",
                "payment_state_history",
                "account_blocks",
                "audit_logs",
            }
    engine.dispose()


def test_create_payment_and_idempotency_scoping(repo_db):
    ids = _seed_prerequisites(repo_db)
    created_at = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)

    payment = repository.create_payment(
        repo_db,
        reference="PL-1001",
        idempotency_key="key-1",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        agent_id=ids["agent_id"],
        account_ref="MTR-123",
        bill_amount=Decimal("350.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("352.50"),
        created_at=created_at,
    )

    assert payment.payment_id is not None
    assert payment.state == PaymentState.INITIATED.value
    assert payment.bill_amount == Decimal("350.00")
    assert payment.fee_amount == Decimal("2.50")
    assert payment.total_amount == Decimal("352.50")
    assert payment.agent_id == ids["agent_id"]

    # Same customer + same idempotency_key must fail uniqueness.
    with pytest.raises(IntegrityError), repo_db.begin_nested():
        repository.create_payment(
            repo_db,
            reference="PL-1002",
            idempotency_key="key-1",
            customer_id=ids["customer_id"],
            wallet_id=ids["wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            account_ref="MTR-123",
            bill_amount=Decimal("350.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("352.50"),
        )

    # Different customer + same idempotency_key is allowed.
    other = repository.create_payment(
        repo_db,
        reference="PL-1003",
        idempotency_key="key-1",
        customer_id=ids["other_customer_id"],
        wallet_id=ids["other_wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="MTR-999",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
    )
    assert other.payment_id != payment.payment_id

    found = repository.get_payment_by_idempotency_key(
        repo_db, ids["customer_id"], "key-1"
    )
    assert found is not None
    assert found.payment_id == payment.payment_id


def test_reserve_or_get_payment_handles_duplicate_idempotency_without_poisoning_tx(repo_db):
    ids = _seed_prerequisites(repo_db)

    first, created_first = repository.reserve_or_get_payment(
        repo_db,
        reference="PL-RES-1",
        idempotency_key="same-key",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
    )
    second, created_second = repository.reserve_or_get_payment(
        repo_db,
        reference="PL-RES-2",
        idempotency_key="same-key",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
    )

    assert created_first is True
    assert created_second is False
    assert second.payment_id == first.payment_id

    # Outer session must remain healthy and committable after collision.
    repository.add_audit_log(
        repo_db,
        actor_id=ids["customer_id"],
        actor_role="CUSTOMER",
        action="IDEMPOTENT_REPLAY",
        target_type="PAYMENT",
        target_id=first.payment_id,
    )
    repo_db.commit()
    assert repository.get_payment_by_reference(repo_db, "PL-RES-1") is not None

    # Non-idempotency IntegrityError (duplicate reference) must still propagate.
    with pytest.raises(IntegrityError):
        repository.reserve_or_get_payment(
            repo_db,
            reference="PL-RES-1",
            idempotency_key="different-key",
            customer_id=ids["other_customer_id"],
            wallet_id=ids["other_wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            account_ref="MTR-2",
            bill_amount=Decimal("50.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("52.50"),
        )


def test_duplicate_reference_and_invalid_agent_fk_are_rejected(repo_db):
    ids = _seed_prerequisites(repo_db)
    repository.create_payment(
        repo_db,
        reference="PL-DUP",
        idempotency_key="k1",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("50.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("52.50"),
    )

    with pytest.raises(IntegrityError), repo_db.begin_nested():
        repository.create_payment(
            repo_db,
            reference="PL-DUP",
            idempotency_key="k2",
            customer_id=ids["other_customer_id"],
            wallet_id=ids["other_wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            account_ref="MTR-2",
            bill_amount=Decimal("50.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("52.50"),
        )

    with pytest.raises(IntegrityError), repo_db.begin_nested():
        repository.create_payment(
            repo_db,
            reference="PL-BAD-AGENT",
            idempotency_key="k3",
            customer_id=ids["customer_id"],
            wallet_id=ids["wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            agent_id=999999,
            account_ref="MTR-1",
            bill_amount=Decimal("50.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("52.50"),
        )


def test_state_transition_history_and_invalid_transition_guards(repo_db):
    ids = _seed_prerequisites(repo_db)
    t0 = datetime(2026, 12, 15, 11, 0, tzinfo=UTC)
    payment = repository.create_payment(
        repo_db,
        reference="PL-HIST-1",
        idempotency_key="hist-1",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
        created_at=t0,
    )

    # Illegal skip Initiated -> Completed must be rejected before writing history.
    with pytest.raises(InvalidStateTransition):
        repository.record_state_transition(
            repo_db, payment, to_state=PaymentState.COMPLETED, changed_at=t0
        )
    assert payment.state == PaymentState.INITIATED.value
    assert len(repository.get_payment_history(repo_db, payment.payment_id)) == 1

    repository.record_state_transition(
        repo_db, payment, to_state=PaymentState.FUNDS_HELD, changed_at=t0 + timedelta(seconds=1)
    )
    repository.record_state_transition(
        repo_db, payment, to_state=PaymentState.SENT_TO_BILLER, changed_at=t0 + timedelta(seconds=2)
    )
    repository.record_state_transition(
        repo_db,
        payment,
        to_state=PaymentState.COMPLETED,
        biller_reference="EC-777",
        changed_at=t0 + timedelta(seconds=3),
    )

    # Duplicate or terminal transition must also be rejected.
    with pytest.raises(InvalidStateTransition):
        repository.record_state_transition(
            repo_db, payment, to_state=PaymentState.COMPLETED, changed_at=t0 + timedelta(seconds=4)
        )
    with pytest.raises(InvalidStateTransition):
        repository.record_state_transition(
            repo_db, payment, to_state=PaymentState.REFUNDED, changed_at=t0 + timedelta(seconds=4)
        )

    fetched = repository.get_payment_by_reference(repo_db, "PL-HIST-1", for_update=True)
    assert fetched is not None
    assert fetched.state == PaymentState.COMPLETED.value
    assert fetched.biller_reference == "EC-777"
    assert repository.get_payment_by_id(repo_db, payment.payment_id) is fetched

    history = repository.get_payment_history(repo_db, payment.payment_id)
    assert [(h.from_state, h.to_state) for h in history] == [
        (None, "Initiated"),
        ("Initiated", "FundsHeld"),
        ("FundsHeld", "SentToBiller"),
        ("SentToBiller", "Completed"),
    ]


def test_list_payments_for_biller_day_filters_biller_cairo_day_and_optional_states(repo_db):
    ids = _seed_prerequisites(repo_db)
    day = date(2026, 12, 15)  # Cairo UTC+2 -> [2026-12-14 22:00Z, 2026-12-15 22:00Z)

    p_cairo_start = repository.create_payment(
        repo_db,
        reference="PL-DAY-START",
        idempotency_key="d0",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
        state=PaymentState.COMPLETED,
        created_at=datetime(2026, 12, 14, 22, 0, tzinfo=UTC),
    )
    p_completed = repository.create_payment(
        repo_db,
        reference="PL-DAY-1",
        idempotency_key="d1",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
        state=PaymentState.COMPLETED,
        created_at=datetime(2026, 12, 15, 21, 59, tzinfo=UTC),
    )
    p_rejected = repository.create_payment(
        repo_db,
        reference="PL-DAY-REJ",
        idempotency_key="d-rej",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
        state=PaymentState.REJECTED,
        created_at=datetime(2026, 12, 15, 12, 0, tzinfo=UTC),
    )
    # 22:00 UTC on Dec 15 is 00:00 Cairo on Dec 16 -> excluded from Dec 15.
    repository.create_payment(
        repo_db,
        reference="PL-NEXT-CAIRO-DAY",
        idempotency_key="d2",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
        state=PaymentState.COMPLETED,
        created_at=datetime(2026, 12, 15, 22, 0, tzinfo=UTC),
    )
    repository.create_payment(
        repo_db,
        reference="PL-OTHER-BILLER",
        idempotency_key="d3",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["other_biller_id"],
        service_id=ids["other_service_id"],
        account_ref="A1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
        state=PaymentState.COMPLETED,
        created_at=datetime(2026, 12, 15, 12, 0, tzinfo=UTC),
    )

    all_for_day = repository.list_payments_for_biller_day(repo_db, ids["biller_id"], day)
    assert [p.reference for p in all_for_day] == [
        p_cairo_start.reference,
        p_completed.reference,
        p_rejected.reference,
    ]

    sent_only = repository.list_payments_for_biller_day(
        repo_db,
        ids["biller_id"],
        day,
        states=(PaymentState.COMPLETED, PaymentState.UNKNOWN),
    )
    assert [p.reference for p in sent_only] == [p_cairo_start.reference, p_completed.reference]
    assert repository.list_payments_for_biller_day(repo_db, ids["biller_id"], day, states=()) == []


def test_get_daily_used_counts_bill_amount_only_for_active_and_completed_states(repo_db):
    ids = _seed_prerequisites(repo_db)
    day = date(2026, 12, 15)
    t = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

    state_amounts = [
        ("k-completed", PaymentState.COMPLETED, Decimal("100.00"), Decimal("2.50")),
        ("k-held", PaymentState.FUNDS_HELD, Decimal("200.00"), Decimal("5.00")),
        ("k-sent", PaymentState.SENT_TO_BILLER, Decimal("300.00"), Decimal("5.00")),
        ("k-unknown", PaymentState.UNKNOWN, Decimal("400.00"), Decimal("5.00")),
        ("k-init", PaymentState.INITIATED, Decimal("500.00"), Decimal("5.00")),
        ("k-failed", PaymentState.FAILED, Decimal("600.00"), Decimal("5.00")),
        ("k-rejected", PaymentState.REJECTED, Decimal("700.00"), Decimal("5.00")),
        ("k-refunded", PaymentState.REFUNDED, Decimal("800.00"), Decimal("5.00")),
    ]
    for idx, (key, state, bill, fee) in enumerate(state_amounts):
        repository.create_payment(
            repo_db,
            reference=f"PL-DU-{idx}",
            idempotency_key=key,
            customer_id=ids["customer_id"],
            wallet_id=ids["wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            account_ref="M1",
            bill_amount=bill,
            fee_amount=fee,
            total_amount=bill + fee,
            state=state,
            created_at=t,
        )

    # Next Cairo day (22:00 UTC == 00:00 Cairo Dec 16) must not count for Dec 15.
    repository.create_payment(
        repo_db,
        reference="PL-DU-NEXT-CAIRO-DAY",
        idempotency_key="k-next",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("999.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("1001.50"),
        state=PaymentState.COMPLETED,
        created_at=datetime(2026, 12, 15, 22, 0, tzinfo=UTC),
    )

    assert repository.get_daily_used(repo_db, ids["customer_id"], day) == Decimal("1000.00")


def test_recent_attempts_account_blocks_wallet_contact_and_audit_logs(repo_db):
    ids = _seed_prerequisites(repo_db)
    now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

    p1 = repository.create_payment(
        repo_db,
        reference="PL-V1",
        idempotency_key="v1",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("10.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("12.50"),
        state=PaymentState.COMPLETED,
        created_at=now - timedelta(seconds=30),
    )
    p2 = repository.create_payment(
        repo_db,
        reference="PL-V2",
        idempotency_key="v2",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("10.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("12.50"),
        state=PaymentState.REJECTED,
        created_at=now - timedelta(seconds=10),
    )
    repository.create_payment(
        repo_db,
        reference="PL-V0",
        idempotency_key="v0",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("10.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("12.50"),
        state=PaymentState.COMPLETED,
        created_at=now - timedelta(seconds=61),
    )

    since = now - timedelta(seconds=60)
    assert repository.get_recent_attempt_timestamps(repo_db, ids["customer_id"], since) == [
        now - timedelta(seconds=30),
        now - timedelta(seconds=10),
    ]
    assert repository.get_recent_attempt_timestamps(
        repo_db, ids["customer_id"], since, include_rejected=False
    ) == [now - timedelta(seconds=30)]
    assert repository.get_recent_attempt_timestamps(
        repo_db, ids["customer_id"], since, exclude_payment_id=p2.payment_id
    ) == [now - timedelta(seconds=30)]

    # Temporary block upsert must never shorten an existing later block.
    block_10m = now + timedelta(minutes=10)
    block_5m = now + timedelta(minutes=5)
    block_20m = now + timedelta(minutes=20)

    repository.set_temporary_block(repo_db, ids["customer_id"], block_10m, updated_at=now)
    saved_shorter = repository.set_temporary_block(
        repo_db, ids["customer_id"], block_5m, updated_at=now + timedelta(seconds=1)
    )
    assert repository._read_utc(saved_shorter.blocked_until) == block_10m

    saved_longer = repository.set_temporary_block(
        repo_db, ids["customer_id"], block_20m, updated_at=now + timedelta(seconds=2)
    )
    assert repository._read_utc(saved_longer.blocked_until) == block_20m

    profile_locked = repository.get_customer_fraud_profile(
        repo_db, ids["customer_id"], for_update=True
    )
    assert profile_locked is not None
    assert profile_locked.blocked_until == block_20m
    assert repository.get_customer_fraud_profile(repo_db, 999999, for_update=True) is None

    # Customer wallet + contact lookup
    contact = repository.get_customer_wallet_contact(
        repo_db, ids["customer_id"], for_update=True
    )
    assert contact == repository.CustomerWalletContact(
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        phone="01000000001",
        verification_level="BASIC",
        status="ACTIVE",
    )
    assert repository.get_customer_wallet_contact(repo_db, 999999) is None

    # Status normalization & clear temporary block
    repository.clear_temporary_block(repo_db, ids["customer_id"], updated_at=now)
    assert repository.set_customer_status(repo_db, ids["customer_id"], " blocked ") is True
    assert repository.set_customer_status(repo_db, 999999, "active") is False

    updated_profile = repository.get_customer_fraud_profile(repo_db, ids["customer_id"])
    assert updated_profile.status == "BLOCKED"
    assert updated_profile.blocked_until is None

    # Audit log writes & queries
    repository.add_audit_log(
        repo_db,
        actor_id=ids["agent_id"],
        actor_role="SUPPORT",
        action="ACCOUNT_BLOCK",
        target_type="CUSTOMER",
        target_id=ids["customer_id"],
        old_value="ACTIVE",
        new_value="BLOCKED",
        reason="fraud review",
        created_at=now,
    )
    repository.add_audit_log(
        repo_db,
        actor_id=None,
        actor_role="SYSTEM",
        action="PAYMENT_HOLD",
        target_type="PAYMENT",
        target_id=p1.payment_id,
        new_value="352.50",
        created_at=now,
    )

    customer_audits = repository.list_audit_logs(
        repo_db, target_type="CUSTOMER", target_id=ids["customer_id"]
    )
    assert len(customer_audits) == 1
    assert customer_audits[0].action == "ACCOUNT_BLOCK"


def test_naive_datetimes_and_invalid_customer_status_are_rejected(repo_db):
    ids = _seed_prerequisites(repo_db)
    naive = datetime(2026, 12, 15, 12, 0)
    aware = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

    with pytest.raises(ValueError, match="timezone-aware"):
        repository.create_payment(
            repo_db,
            reference="PL-NAIVE",
            idempotency_key="n1",
            customer_id=ids["customer_id"],
            wallet_id=ids["wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            account_ref="M1",
            bill_amount=Decimal("10.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("12.50"),
            created_at=naive,
        )

    payment = repository.create_payment(
        repo_db,
        reference="PL-AWARE",
        idempotency_key="a1",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("10.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("12.50"),
        created_at=aware,
    )

    with pytest.raises(ValueError, match="timezone-aware"):
        repository.record_state_transition(
            repo_db, payment, to_state=PaymentState.FUNDS_HELD, changed_at=naive
        )

    with pytest.raises(ValueError, match="timezone-aware"):
        repository.get_recent_attempt_timestamps(repo_db, ids["customer_id"], naive)

    with pytest.raises(ValueError, match="timezone-aware"):
        repository.set_temporary_block(repo_db, ids["customer_id"], naive)

    with pytest.raises(ValueError, match="timezone-aware"):
        repository.set_temporary_block(repo_db, ids["customer_id"], aware, updated_at=naive)

    with pytest.raises(ValueError, match="timezone-aware"):
        repository.clear_temporary_block(repo_db, ids["customer_id"], updated_at=naive)

    with pytest.raises(ValueError, match="timezone-aware"):
        repository.add_audit_log(
            repo_db,
            actor_id=None,
            actor_role="SYSTEM",
            action="TEST",
            target_type="PAYMENT",
            target_id=payment.payment_id,
            created_at=naive,
        )

    for bad_status in ("", "   ", "SUSPENDED", None):
        with pytest.raises(ValueError):
            repository.set_customer_status(repo_db, ids["customer_id"], bad_status)
    with pytest.raises(TypeError):
        repository.set_customer_status(repo_db, ids["customer_id"], 123)


def test_repository_functions_do_not_commit_transactions(repo_db):
    ids = _seed_prerequisites(repo_db)
    repo_db.commit()

    repository.create_payment(
        repo_db,
        reference="PL-NOCOMMIT",
        idempotency_key="nc-1",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("25.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("27.50"),
    )
    repo_db.rollback()

    assert repository.get_payment_by_reference(repo_db, "PL-NOCOMMIT") is None


def test_biller_name_agent_wallet_retry_check_and_stale_sent_lookup(repo_db):
    ids = _seed_prerequisites(repo_db)
    agent_wallet_id = repo_db.execute(
        text("INSERT INTO wallets (customer_id) VALUES (:c) RETURNING wallet_id"),
        {"c": ids["agent_id"]},
    ).scalar_one()

    assert repository.get_biller_name(repo_db, ids["biller_id"]) == "ElectroCo"
    assert repository.get_biller_name(repo_db, 999999) is None

    assert repository.get_agent_wallet_id(repo_db, ids["agent_id"]) == agent_wallet_id
    # Non-agent customer must not be returned as an agent wallet.
    assert repository.get_agent_wallet_id(repo_db, ids["customer_id"]) is None
    assert repository.get_agent_wallet_id(repo_db, 999999) is None

    t0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    stale_sent = repository.create_payment(
        repo_db,
        reference="PL-STALE-1",
        idempotency_key="st-1",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("10.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("12.50"),
        state=PaymentState.SENT_TO_BILLER,
        created_at=t0 - timedelta(seconds=90),
    )
    # Recent SentToBiller and non-SentToBiller rows must be ignored.
    repository.create_payment(
        repo_db,
        reference="PL-FRESH-1",
        idempotency_key="st-2",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("10.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("12.50"),
        state=PaymentState.SENT_TO_BILLER,
        created_at=t0 - timedelta(seconds=30),
    )
    repository.create_payment(
        repo_db,
        reference="PL-STALE-DONE",
        idempotency_key="st-3",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("10.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("12.50"),
        state=PaymentState.COMPLETED,
        created_at=t0 - timedelta(seconds=120),
    )

    cutoff = t0 - timedelta(seconds=60)
    stale_rows = repository.list_stale_sent_payments(repo_db, cutoff, skip_locked=True)
    assert [p.reference for p in stale_rows] == [stale_sent.reference]

    with pytest.raises(ValueError, match="timezone-aware"):
        repository.list_stale_sent_payments(repo_db, datetime(2026, 12, 15, 12, 0))

    assert repository.has_retry_attempts(repo_db, stale_sent.payment_id) is False
    repo_db.execute(
        text(
            "INSERT INTO retry_attempts (payment_id, reference, biller_code, attempt_no, scheduled_at) "
            "VALUES (:p, :r, 'electroco', 1, :at)"
        ).bindparams(sa.bindparam("at", type_=sa.DateTime(timezone=True))),
        {"p": stale_sent.payment_id, "r": stale_sent.reference, "at": t0},
    )
    assert repository.has_retry_attempts(repo_db, stale_sent.payment_id) is True
