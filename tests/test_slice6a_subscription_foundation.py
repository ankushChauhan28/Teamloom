"""
Slice 6a Tests: Subscription data foundation, plan catalog, migration, signup & cleanup.
"""

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.plans import calculate_plan_quote
from app.models.organization import Organization, OrgStatus
from app.models.subscription import Subscription, SubscriptionStatus
from app.models.user import User
from app.services.auth_service import cleanup_unverified_signups
from tests.conftest import TEST_DATABASE_URL


def _get_alembic_config(db_url: str) -> Config:
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ini_path = os.path.join(base_dir, "alembic.ini")
    cfg = Config(ini_path)
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.mark.asyncio
async def test_migration_slice6a_backfill_and_reversibility(capsys: pytest.CaptureFixture[str]) -> None:
    """
    Verifies Slice 6a migration:
    - Internal orgs backfill as 'active' with null plan/cycle/seat_limit/period_end.
    - Non-internal orgs backfill as 'pending_payment'.
    - Non-internal orgs whose Organization.status != 'pending_payment' are reported.
    - Downgrade drops subscriptions table cleanly and re-upgrade succeeds.
    """
    temp_db_name = f"test_slice6a_mig_{uuid.uuid4().hex[:8]}"
    base_url = make_url(TEST_DATABASE_URL)
    admin_url = base_url.set(database="postgres")
    temp_db_url = base_url.set(database=temp_db_name)

    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with admin_engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{temp_db_name}"'))
    finally:
        await admin_engine.dispose()

    cfg = _get_alembic_config(temp_db_url.render_as_string(hide_password=False))
    temp_engine = create_async_engine(temp_db_url)

    try:
        await asyncio.to_thread(command.upgrade, cfg, "q7r8s9t0u1v2")

        async with temp_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO organizations (id, name, status, is_internal) VALUES "
                    "(501, 'Internal Test Org', 'active', true), "
                    "(502, 'Normal Pending Org', 'pending_payment', false), "
                    "(503, 'Anomalous Active Org', 'active', false)"
                )
            )

        await asyncio.to_thread(command.upgrade, cfg, "r8s9t0u1v2w3")
        captured = capsys.readouterr()
        assert "Anomalous Active Org" in captured.out
        assert "id=503" in captured.out

        async with temp_engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT organization_id, status, plan_code, billing_cycle, seat_limit, "
                        "current_period_start, current_period_end "
                        "FROM subscriptions WHERE organization_id IN (501, 502, 503) "
                        "ORDER BY organization_id"
                    )
                )
            ).fetchall()

            assert len(rows) == 3
            assert rows[0] == (501, "active", None, None, None, None, None)
            assert rows[1] == (502, "pending_payment", None, None, None, None, None)
            assert rows[2] == (503, "pending_payment", None, None, None, None, None)

        await asyncio.to_thread(command.downgrade, cfg, "q7r8s9t0u1v2")

        async with temp_engine.connect() as conn:
            table_exists = (
                await conn.execute(
                    text("SELECT to_regclass('public.subscriptions')")
                )
            ).scalar_one()
            assert table_exists is None

        await asyncio.to_thread(command.upgrade, cfg, "head")
    finally:
        await temp_engine.dispose()
        cleanup_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            async with cleanup_engine.connect() as conn:
                await conn.execute(
                    text(
                        f"""
                        SELECT pg_terminate_backend(pg_stat_activity.pid)
                        FROM pg_stat_activity
                        WHERE pg_stat_activity.datname = '{temp_db_name}'
                          AND pid <> pg_backend_pid();
                        """
                    )
                )
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db_name}"'))
        finally:
            await cleanup_engine.dispose()


@pytest.mark.asyncio
async def test_signup_creates_exactly_one_pending_subscription(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    response = await client.post(
        "/auth/signup",
        json={
            "company_name": "Sub Test Co",
            "full_name": "Sub Admin",
            "email": "sub.admin@example.com",
            "password": "Password123!",
        },
    )
    assert response.status_code == 201

    org = (
        await db_session.execute(
            select(Organization).where(Organization.name == "Sub Test Co")
        )
    ).scalar_one()
    assert org.status == OrgStatus.PENDING_PAYMENT.value

    subs = (
        await db_session.execute(
            select(Subscription).where(Subscription.organization_id == org.id)
        )
    ).scalars().all()
    assert len(subs) == 1
    sub = subs[0]
    assert sub.status == SubscriptionStatus.PENDING_PAYMENT.value
    assert sub.plan_code is None
    assert sub.billing_cycle is None
    assert sub.seat_limit is None
    assert sub.current_period_start is None
    assert sub.current_period_end is None
    assert sub.created_at is not None
    assert sub.updated_at is not None


@pytest.mark.asyncio
async def test_subscription_unique_per_organization(
    db_session: AsyncSession,
    test_org: Organization,
) -> None:
    existing_count = (
        await db_session.execute(
            select(func.count(Subscription.id)).where(
                Subscription.organization_id == test_org.id
            )
        )
    ).scalar_one()
    assert existing_count == 1

    duplicate = Subscription(
        organization_id=test_org.id,
        status=SubscriptionStatus.ACTIVE.value,
    )
    db_session.add(duplicate)
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


@pytest.mark.asyncio
async def test_cleanup_unverified_signups_deletes_subscription_cleanly(
    client: AsyncClient,
    db_session: AsyncSession,
    test_org: Organization,
) -> None:
    response = await client.post(
        "/auth/signup",
        json={
            "company_name": "Stale Unpaid Co",
            "full_name": "Stale Admin",
            "email": "stale.unpaid@example.com",
            "password": "Password123!",
        },
    )
    assert response.status_code == 201

    org = (
        await db_session.execute(
            select(Organization).where(Organization.name == "Stale Unpaid Co")
        )
    ).scalar_one()
    admin = (
        await db_session.execute(
            select(User).where(User.organization_id == org.id)
        )
    ).scalar_one()
    admin.created_at = datetime.now(UTC) - timedelta(days=8)
    await db_session.commit()

    deleted = await cleanup_unverified_signups(db_session)
    assert deleted == 1

    org_after = (
        await db_session.execute(
            select(Organization).where(Organization.id == org.id)
        )
    ).scalar_one_or_none()
    sub_after = (
        await db_session.execute(
            select(Subscription).where(Subscription.organization_id == org.id)
        )
    ).scalar_one_or_none()
    assert org_after is None
    assert sub_after is None

    # Internal test_org and its subscription remain untouched
    internal_sub = (
        await db_session.execute(
            select(Subscription).where(Subscription.organization_id == test_org.id)
        )
    ).scalar_one_or_none()
    assert internal_sub is not None


@pytest.mark.parametrize(
    ("plan_code", "cycle", "expected_seats", "expected_paise"),
    [
        ("starter", "monthly", 20, 150_000),
        ("starter", "quarterly", 20, 405_000),
        ("starter", "yearly", 20, 1_440_000),
        ("growth", "monthly", 50, 350_000),
        ("growth", "quarterly", 50, 945_000),
        ("growth", "yearly", 50, 3_360_000),
        ("business", "monthly", 100, 600_000),
        ("business", "quarterly", 100, 1_620_000),
        ("business", "yearly", 100, 5_760_000),
    ],
)
def test_plan_catalog_fixed_plans(
    plan_code: str,
    cycle: str,
    expected_seats: int,
    expected_paise: int,
) -> None:
    quote = calculate_plan_quote(plan_code, cycle)
    assert quote.plan_code == plan_code
    assert quote.billing_cycle == cycle
    assert quote.seat_limit == expected_seats
    assert quote.total_price_paise == expected_paise
    assert type(quote.total_price_paise) is int


@pytest.mark.parametrize(
    ("seats", "cycle", "expected_paise"),
    [
        (1, "monthly", 10_000),
        (1, "quarterly", 27_000),
        (1, "yearly", 96_000),
        (35, "quarterly", 945_000),
        (500, "monthly", 5_000_000),
        (500, "quarterly", 13_500_000),
        (500, "yearly", 48_000_000),
    ],
)
def test_plan_catalog_custom_boundaries_valid(
    seats: int,
    cycle: str,
    expected_paise: int,
) -> None:
    quote = calculate_plan_quote("custom", cycle, seats=seats)
    assert quote.plan_code == "custom"
    assert quote.billing_cycle == cycle
    assert quote.seat_limit == seats
    assert quote.total_price_paise == expected_paise
    assert type(quote.total_price_paise) is int


@pytest.mark.parametrize(
    ("plan_code", "cycle", "seats"),
    [
        ("custom", "monthly", 0),
        ("custom", "monthly", 501),
        ("custom", "monthly", -5),
        ("custom", "monthly", None),
        ("custom", "monthly", True),
        ("starter", "monthly", 20),
        ("enterprise", "monthly", None),
        ("starter", "weekly", None),
        ("", "monthly", None),
        ("starter", "", None),
    ],
)
def test_plan_catalog_rejects_invalid_inputs(
    plan_code: str,
    cycle: str,
    seats: int | None,
) -> None:
    with pytest.raises(ValueError):
        calculate_plan_quote(plan_code, cycle, seats=seats)
