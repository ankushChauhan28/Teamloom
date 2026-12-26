"""
Slice 6b Tests: pending_payment gating, /users/me billing fields, manual activation CLI & audit log migration.
"""

import asyncio
import os
import re
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from alembic import command
from alembic.config import Config
from fastapi.routing import APIRoute
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.audit_log import AuditLog
from app.models.organization import Organization, OrgStatus
from app.models.subscription import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.services.subscription_service import activate_subscription_manually
from tests.conftest import TEST_DATABASE_URL


def _get_alembic_config(db_url: str) -> Config:
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ini_path = os.path.join(base_dir, "alembic.ini")
    cfg = Config(ini_path)
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


ALLOWLISTED_ROUTES: set[tuple[str, str]] = {
    ("GET", "/"),
    ("GET", "/users/me"),
    ("POST", "/auth/signup"),
    ("POST", "/auth/verify-email"),
    ("POST", "/auth/resend-verification"),
    ("POST", "/auth/login"),
    ("POST", "/auth/swagger-login"),
    ("POST", "/auth/refresh"),
    ("POST", "/auth/logout"),
    ("POST", "/auth/change-password"),
    ("POST", "/auth/accept-invite"),
    ("POST", "/auth/forgot-password"),
    ("POST", "/auth/reset-password"),
}

MINIMAL_BODIES: dict[tuple[str, str], dict] = {
    ("POST", "/users/employees"): {
        "full_name": "New Emp",
        "email": "new.emp@example.com",
        "access_level": 3,
    },
    ("POST", "/users/{user_id}/reinvite"): {
        "full_name": "Reinvite Emp",
        "access_level": 3,
    },
    ("PATCH", "/users/me"): {"full_name": "Updated Name"},
    ("PATCH", "/users/{user_id}/reports-to"): {"reports_to_id": None},
    ("POST", "/tasks/"): {
        "title": "Test Task",
        "description": "Desc",
        "priority": "LOW",
        "due_datetime": (datetime.now(UTC) + timedelta(days=2)).isoformat(),
        "assigned_to": 1,
    },
    ("PATCH", "/tasks/{id}"): {"title": "Updated", "version": 1},
    ("POST", "/leaves/"): {
        "start_date": (date.today() + timedelta(days=5)).isoformat(),
        "end_date": (date.today() + timedelta(days=6)).isoformat(),
        "reason": "Personal",
    },
    ("PATCH", "/leaves/{id}"): {"status": "APPROVED"},
}


async def _create_org_with_admin(
    db_session: AsyncSession,
    *,
    name: str,
    email: str,
    org_status: str = OrgStatus.PENDING_PAYMENT.value,
    sub_status: str | None = SubscriptionStatus.PENDING_PAYMENT.value,
    is_internal: bool = False,
    is_email_verified: bool = True,
) -> tuple[Organization, User, dict[str, str]]:
    org = Organization(name=name, status=org_status, is_internal=is_internal)
    db_session.add(org)
    await db_session.flush()

    if sub_status is not None:
        db_session.add(Subscription(organization_id=org.id, status=sub_status))

    admin = User(
        full_name=f"{name} Admin",
        email=email,
        hashed_password=hash_password("Password123!"),
        role=UserRole.ADMIN,
        access_level=1,
        employee_code=None,
        is_email_verified=is_email_verified,
        email_verified_at=datetime.now(UTC) if is_email_verified else None,
        must_change_password=False,
        organization_id=org.id,
    )
    db_session.add(admin)
    await db_session.commit()
    await db_session.refresh(org)
    await db_session.refresh(admin)

    token = create_access_token(email=admin.email, role=admin.role.value)
    return org, admin, {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_every_non_allowlisted_route_blocked_for_pending_payment(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """
    Verifies every registered OpenAPI route is either explicitly allowlisted or
    returns HTTP 402 with code 'payment_required' when subscription is pending_payment.
    """
    _, _, headers = await _create_org_with_admin(
        db_session,
        name="Gate Check Co",
        email="gate.admin@example.com",
        sub_status=SubscriptionStatus.PENDING_PAYMENT.value,
    )

    paths = app.openapi()["paths"]
    checked_count = 0

    for path, path_item in paths.items():
        for method_lower in path_item.keys():
            method = method_lower.upper()
            if method in {"HEAD", "OPTIONS", "PARAMETERS"}:
                continue
            key = (method, path)
            if key in ALLOWLISTED_ROUTES:
                continue

            concrete_path = re.sub(r"\{[^}]+\}", "1", path)
            kwargs: dict = {"headers": headers}
            if key in MINIMAL_BODIES:
                kwargs["json"] = MINIMAL_BODIES[key]

            resp = await client.request(method, concrete_path, **kwargs)
            assert resp.status_code == 402, (
                f"Expected 402 for {method} {path}, got {resp.status_code}: {resp.text}"
            )
            body = resp.json()
            assert body.get("code") == "payment_required"
            assert isinstance(body.get("detail"), str) and len(body["detail"]) > 0
            checked_count += 1

    assert checked_count >= 20


@pytest.mark.asyncio
async def test_billing_reads_subscription_status_not_organization_status(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    # Org.status='active' but Subscription.status='pending_payment' -> MUST block (402)
    _, _, headers_blocked = await _create_org_with_admin(
        db_session,
        name="Mismatch Blocked Co",
        email="mismatch.blocked@example.com",
        org_status=OrgStatus.ACTIVE.value,
        sub_status=SubscriptionStatus.PENDING_PAYMENT.value,
    )
    resp_blocked = await client.get("/tasks/", headers=headers_blocked)
    assert resp_blocked.status_code == 402
    assert resp_blocked.json()["code"] == "payment_required"

    # Org.status='pending_payment' but Subscription.status='active' -> MUST allow (200)
    _, _, headers_allowed = await _create_org_with_admin(
        db_session,
        name="Mismatch Allowed Co",
        email="mismatch.allowed@example.com",
        org_status=OrgStatus.PENDING_PAYMENT.value,
        sub_status=SubscriptionStatus.ACTIVE.value,
    )
    resp_allowed = await client.get("/tasks/", headers=headers_allowed)
    assert resp_allowed.status_code == 200


@pytest.mark.asyncio
async def test_missing_subscription_is_blocked_for_non_internal_org(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, _, headers = await _create_org_with_admin(
        db_session,
        name="No Sub Co",
        email="nosub.admin@example.com",
        org_status=OrgStatus.ACTIVE.value,
        sub_status=None,
        is_internal=False,
    )
    resp = await client.get("/tasks/", headers=headers)
    assert resp.status_code == 402
    assert resp.json()["code"] == "payment_required"


@pytest.mark.asyncio
async def test_internal_and_active_orgs_unaffected_and_users_me_fields(
    client: AsyncClient,
    db_session: AsyncSession,
    admin_headers: dict[str, str],
) -> None:
    # Internal test_org (from conftest)
    resp_internal = await client.get("/users/me", headers=admin_headers)
    assert resp_internal.status_code == 200
    assert resp_internal.json()["is_internal"] is True
    assert resp_internal.json()["subscription_status"] == "active"

    resp_tasks = await client.get("/tasks/", headers=admin_headers)
    assert resp_tasks.status_code == 200

    # Pending payment org can still access /users/me and sees subscription_status
    _, _, pending_headers = await _create_org_with_admin(
        db_session,
        name="Pending Me Co",
        email="pending.me@example.com",
        sub_status=SubscriptionStatus.PENDING_PAYMENT.value,
    )
    resp_me = await client.get("/users/me", headers=pending_headers)
    assert resp_me.status_code == 200
    assert resp_me.json()["is_internal"] is False
    assert resp_me.json()["subscription_status"] == "pending_payment"


@pytest.mark.asyncio
async def test_manual_activation_success_and_audit_log(
    db_session: AsyncSession,
) -> None:
    org, admin, _ = await _create_org_with_admin(
        db_session,
        name="Manual Activate Co",
        email="activate.me@example.com",
        sub_status=SubscriptionStatus.PENDING_PAYMENT.value,
        is_email_verified=True,
    )

    sub, audit = await activate_subscription_manually(
        db_session,
        admin_email=admin.email,
        plan_code="custom",
        billing_cycle="quarterly",
        seats=35,
        operator="Ankush",
        reason="Manual UPI payment verified",
    )

    assert sub.status == SubscriptionStatus.ACTIVE.value
    assert sub.plan_code == "custom"
    assert sub.billing_cycle == "quarterly"
    assert sub.seat_limit == 35
    assert sub.current_period_start is not None
    assert sub.current_period_end is not None
    assert sub.current_period_end > sub.current_period_start

    assert audit.organization_id == org.id
    assert audit.action == "manual_subscription_activation"
    assert audit.operator == "Ankush"
    assert audit.reason == "Manual UPI payment verified"
    assert audit.details["seat_limit"] == 35
    assert audit.details["total_price_paise"] == 945_000


@pytest.mark.asyncio
async def test_manual_activation_refusals(
    db_session: AsyncSession,
    test_org: Organization,
    admin_user: User,
    employee_user: User,
) -> None:
    # 1. Internal org refused
    with pytest.raises(ValueError, match="internal"):
        await activate_subscription_manually(
            db_session,
            admin_email=admin_user.email,
            plan_code="starter",
            billing_cycle="monthly",
            seats=None,
            operator="Op",
            reason="Test",
        )

    # 2. Non-admin refused
    with pytest.raises(ValueError, match="Tier-1 admin"):
        await activate_subscription_manually(
            db_session,
            admin_email=employee_user.email,
            plan_code="starter",
            billing_cycle="monthly",
            seats=None,
            operator="Op",
            reason="Test",
        )

    # 3. Unverified admin email refused
    _, unverified_admin, _ = await _create_org_with_admin(
        db_session,
        name="Unverified Co",
        email="unverified.activate@example.com",
        is_email_verified=False,
    )
    with pytest.raises(ValueError, match="not verified"):
        await activate_subscription_manually(
            db_session,
            admin_email=unverified_admin.email,
            plan_code="starter",
            billing_cycle="monthly",
            seats=None,
            operator="Op",
            reason="Test",
        )

    # 4. Already active subscription refused
    active_org, active_admin, _ = await _create_org_with_admin(
        db_session,
        name="Already Active Co",
        email="already.active@example.com",
        sub_status=SubscriptionStatus.ACTIVE.value,
        is_email_verified=True,
    )
    with pytest.raises(ValueError, match="pending_payment"):
        await activate_subscription_manually(
            db_session,
            admin_email=active_admin.email,
            plan_code="starter",
            billing_cycle="monthly",
            seats=None,
            operator="Op",
            reason="Test",
        )

    # Verify no audit log was created for refused orgs
    audits = (
        await db_session.execute(
            select(AuditLog).where(AuditLog.organization_id == active_org.id)
        )
    ).scalars().all()
    assert len(audits) == 0


@pytest.mark.asyncio
async def test_migration_slice6b_audit_logs_up_and_down() -> None:
    temp_db_name = f"test_slice6b_mig_{uuid.uuid4().hex[:8]}"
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
        await asyncio.to_thread(command.upgrade, cfg, "r8s9t0u1v2w3")
        await asyncio.to_thread(command.upgrade, cfg, "s9t0u1v2w3x4")

        async with temp_engine.connect() as conn:
            exists_up = (
                await conn.execute(text("SELECT to_regclass('public.audit_logs')"))
            ).scalar_one()
            assert exists_up == "audit_logs"

        await asyncio.to_thread(command.downgrade, cfg, "r8s9t0u1v2w3")

        async with temp_engine.connect() as conn:
            exists_down = (
                await conn.execute(text("SELECT to_regclass('public.audit_logs')"))
            ).scalar_one()
            assert exists_down is None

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
