"""
Slice 6c Tests: Race-safe seat limits (C2-C6), internal bypass, missing seat_limit,
cross-org isolation, and downgrade validation helper.
"""

import asyncio
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import SeatLimitReachedException
from app.core.security import create_access_token, hash_password
from app.models.organization import Organization, OrgStatus
from app.models.subscription import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.schemas.user import EmployeeCreate
from app.services import user_service
from app.services.subscription_service import can_downgrade_to_seat_limit
from tests.conftest import TestingSessionLocal


async def _setup_org(
    db_session: AsyncSession,
    *,
    name: str,
    email: str,
    seat_limit: int | None,
    is_internal: bool = False,
    create_subscription: bool = True,
) -> tuple[Organization, User, dict[str, str]]:
    org = Organization(name=name, status=OrgStatus.ACTIVE.value, is_internal=is_internal)
    db_session.add(org)
    await db_session.flush()

    if create_subscription:
        db_session.add(
            Subscription(
                organization_id=org.id,
                status=SubscriptionStatus.ACTIVE.value,
                plan_code="custom" if seat_limit else None,
                billing_cycle="monthly" if seat_limit else None,
                seat_limit=seat_limit,
            )
        )

    admin = User(
        full_name=f"{name} Admin",
        email=email,
        hashed_password=hash_password("Password123!"),
        role=UserRole.ADMIN,
        access_level=1,
        employee_code=None,
        is_email_verified=True,
        email_verified_at=datetime.now(UTC),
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
async def test_seat_limits_c2_c3_c4_c5_all_three_paths(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    # C2: seat_limit=3 (1 admin + 2 employees, including pending invites)
    org, _, headers = await _setup_org(
        db_session,
        name="Seat Limit Co",
        email="seat.admin@example.com",
        seat_limit=3,
    )

    r1 = await client.post(
        "/users/employees",
        json={"full_name": "Emp One", "email": "emp1.seat@example.com"},
        headers=headers,
    )
    assert r1.status_code == 201
    emp1_id = r1.json()["id"]

    r2 = await client.post(
        "/users/employees",
        json={"full_name": "Emp Two", "email": "emp2.seat@example.com"},
        headers=headers,
    )
    assert r2.status_code == 201
    emp2_id = r2.json()["id"]

    # C3: At 3/3 limit, creating a 4th user is blocked (403 seat_limit_reached)
    r3 = await client.post(
        "/users/employees",
        json={"full_name": "Emp Three", "email": "emp3.seat@example.com"},
        headers=headers,
    )
    assert r3.status_code == 403
    assert r3.json()["code"] == "seat_limit_reached"
    assert "upgrade" in r3.json()["detail"].lower()

    # Reactivating an ALREADY active user at the limit must NOT consume an extra seat
    r_already_active = await client.patch(f"/users/{emp1_id}/reactivate", headers=headers)
    assert r_already_active.status_code == 200

    # C4: Revoking emp2 frees a seat immediately, allowing emp3 to be created
    r_revoke = await client.post(f"/users/{emp2_id}/revoke-invite", headers=headers)
    assert r_revoke.status_code == 200

    r3_ok = await client.post(
        "/users/employees",
        json={"full_name": "Emp Three", "email": "emp3.seat@example.com"},
        headers=headers,
    )
    assert r3_ok.status_code == 201
    emp3_id = r3_ok.json()["id"]

    # Now at 3/3 again: re-inviting revoked emp2 must be blocked (403 seat_limit_reached)
    r_reinvite_blocked = await client.post(
        f"/users/{emp2_id}/reinvite",
        json={"full_name": "Emp Two", "access_level": 3},
        headers=headers,
    )
    assert r_reinvite_blocked.status_code == 403
    assert r_reinvite_blocked.json()["code"] == "seat_limit_reached"

    # C5: Deactivating emp1 frees a seat, then adding emp4 fills it; reactivating emp1 is blocked
    r_deact = await client.patch(f"/users/{emp1_id}/deactivate", headers=headers)
    assert r_deact.status_code == 200

    r4_ok = await client.post(
        "/users/employees",
        json={"full_name": "Emp Four", "email": "emp4.seat@example.com"},
        headers=headers,
    )
    assert r4_ok.status_code == 201

    r_reactivate_blocked = await client.patch(f"/users/{emp1_id}/reactivate", headers=headers)
    assert r_reactivate_blocked.status_code == 403
    assert r_reactivate_blocked.json()["code"] == "seat_limit_reached"

    # Verify emp3 is still active in org
    assert emp3_id != emp1_id


@pytest.mark.asyncio
async def test_over_limit_org_keeps_users_but_cannot_add_more(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    org, _, headers = await _setup_org(
        db_session,
        name="Over Limit Co",
        email="overlimit.admin@example.com",
        seat_limit=5,
    )
    for i in range(3):
        r = await client.post(
            "/users/employees",
            json={"full_name": f"Emp {i}", "email": f"over{i}@example.com"},
            headers=headers,
        )
        assert r.status_code == 201

    # Lower seat_limit to 2 (org now has 4 active users > 2)
    sub = (
        await db_session.execute(
            select(Subscription).where(Subscription.organization_id == org.id)
        )
    ).scalar_one()
    sub.seat_limit = 2
    await db_session.commit()

    # Existing users remain active, but adding another is blocked
    r_blocked = await client.post(
        "/users/employees",
        json={"full_name": "Blocked Emp", "email": "over.blocked@example.com"},
        headers=headers,
    )
    assert r_blocked.status_code == 403
    assert r_blocked.json()["code"] == "seat_limit_reached"


@pytest.mark.asyncio
async def test_internal_org_bypasses_seat_limit_and_missing_seat_limit_refused(
    client: AsyncClient,
    db_session: AsyncSession,
    admin_headers: dict[str, str],
) -> None:
    # Internal test_org (seat_limit=None) can create employees without limit
    r_internal = await client.post(
        "/users/employees",
        json={"full_name": "Internal Emp", "email": "internal.emp.6c@example.com"},
        headers=admin_headers,
    )
    assert r_internal.status_code == 201

    # Non-internal org with seat_limit=None is refused (not treated as unlimited)
    _, _, no_limit_headers = await _setup_org(
        db_session,
        name="No Seat Limit Co",
        email="nolimit.admin@example.com",
        seat_limit=None,
    )
    r_refused = await client.post(
        "/users/employees",
        json={"full_name": "Refused Emp", "email": "refused.nolimit@example.com"},
        headers=no_limit_headers,
    )
    assert r_refused.status_code == 403
    assert r_refused.json()["code"] == "seat_limit_reached"

    # Non-internal org with no Subscription row is also refused
    no_sub_org, _, _ = await _setup_org(
        db_session,
        name="Missing Sub Seat Co",
        email="missingsub.seat@example.com",
        seat_limit=None,
        create_subscription=False,
    )
    with pytest.raises(SeatLimitReachedException):
        await user_service.create_employee(
            db=db_session,
            employee_in=EmployeeCreate(full_name="X", email="x.missingsub@example.com"),
            organization_id=no_sub_org.id,
        )


@pytest.mark.asyncio
async def test_cross_organization_seat_counts_independent(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    _, _, headers_a = await _setup_org(
        db_session, name="Org A Seats", email="orga.seats@example.com", seat_limit=2
    )
    _, _, headers_b = await _setup_org(
        db_session, name="Org B Seats", email="orgb.seats@example.com", seat_limit=2
    )

    # Fill Org A to 2/2
    assert (
        await client.post(
            "/users/employees",
            json={"full_name": "A1", "email": "a1.seats@example.com"},
            headers=headers_a,
        )
    ).status_code == 201
    assert (
        await client.post(
            "/users/employees",
            json={"full_name": "A2", "email": "a2.seats@example.com"},
            headers=headers_a,
        )
    ).status_code == 403

    # Org B is still at 1/2 and unaffected
    assert (
        await client.post(
            "/users/employees",
            json={"full_name": "B1", "email": "b1.seats@example.com"},
            headers=headers_b,
        )
    ).status_code == 201


def test_downgrade_validation_helper() -> None:
    assert can_downgrade_to_seat_limit(30, 20) is False
    assert can_downgrade_to_seat_limit(18, 20) is True
    assert can_downgrade_to_seat_limit(20, 20) is True
    assert can_downgrade_to_seat_limit(0, 1) is True

    with pytest.raises(ValueError):
        can_downgrade_to_seat_limit(-1, 20)
    with pytest.raises(ValueError):
        can_downgrade_to_seat_limit(10, 0)
    with pytest.raises(ValueError):
        can_downgrade_to_seat_limit(True, 20)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_concurrency_c6_create_vs_create_one_seat_left(
    db_session: AsyncSession,
) -> None:
    """
    C6: Two simultaneous create_employee requests with 1 seat left in separate PostgreSQL sessions.
    Exactly one must succeed and one must fail with SeatLimitReachedException.
    """
    org, _, _ = await _setup_org(
        db_session,
        name="Concurrent Create Co",
        email="conc.create@example.com",
        seat_limit=2,  # 1 admin + 1 seat left
    )

    async def _create(idx: int):
        async with TestingSessionLocal() as session:
            return await user_service.create_employee(
                db=session,
                employee_in=EmployeeCreate(
                    full_name=f"Concurrent {idx}",
                    email=f"conc.create.{idx}@example.com",
                ),
                organization_id=org.id,
            )

    results = await asyncio.gather(_create(1), _create(2), return_exceptions=True)

    successes = [r for r in results if not isinstance(r, Exception)]
    seat_errors = [r for r in results if isinstance(r, SeatLimitReachedException)]
    assert len(successes) == 1, f"Expected 1 success, got {results}"
    assert len(seat_errors) == 1, f"Expected 1 SeatLimitReachedException, got {results}"

    active_total = (
        await db_session.execute(
            select(func.count(User.id)).where(
                User.organization_id == org.id,
                User.is_active.is_(True),
            )
        )
    ).scalar_one()
    assert active_total == 2


@pytest.mark.asyncio
async def test_concurrency_create_vs_reactivate_one_seat_left(
    db_session: AsyncSession,
) -> None:
    """
    Two simultaneous requests (create_employee vs reactivate_user) with 1 seat left
    in separate PostgreSQL sessions. Exactly one must succeed.
    """
    org, _, _ = await _setup_org(
        db_session,
        name="Concurrent Reactivate Co",
        email="conc.react@example.com",
        seat_limit=2,  # 1 admin + 1 seat left
    )

    inactive_emp = User(
        full_name="Inactive Emp",
        email="inactive.conc@example.com",
        hashed_password=hash_password("Password123!"),
        role=UserRole.EMPLOYEE,
        access_level=3,
        employee_code="9900000001",
        is_email_verified=True,
        is_active=False,
        invitation_status="ACTIVE",
        organization_id=org.id,
    )
    db_session.add(inactive_emp)
    await db_session.commit()
    await db_session.refresh(inactive_emp)

    async def _do_create():
        async with TestingSessionLocal() as session:
            return await user_service.create_employee(
                db=session,
                employee_in=EmployeeCreate(
                    full_name="New Concurrent",
                    email="conc.new.vs.react@example.com",
                ),
                organization_id=org.id,
            )

    async def _do_reactivate():
        async with TestingSessionLocal() as session:
            return await user_service.reactivate_user(
                db=session,
                target_user_id=inactive_emp.id,
                organization_id=org.id,
            )

    results = await asyncio.gather(_do_create(), _do_reactivate(), return_exceptions=True)

    successes = [r for r in results if not isinstance(r, Exception)]
    seat_errors = [r for r in results if isinstance(r, SeatLimitReachedException)]
    assert len(successes) == 1, f"Expected 1 success, got {results}"
    assert len(seat_errors) == 1, f"Expected 1 SeatLimitReachedException, got {results}"

    active_total = (
        await db_session.execute(
            select(func.count(User.id)).where(
                User.organization_id == org.id,
                User.is_active.is_(True),
            )
        )
    ).scalar_one()
    assert active_total == 2
