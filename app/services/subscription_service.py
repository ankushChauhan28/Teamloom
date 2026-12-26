"""
Subscription service helpers (Slice 6b manual operator activation).
"""

import calendar
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.plans import BILLING_CYCLES, calculate_plan_quote
from app.models.audit_log import AuditLog
from app.models.organization import Organization
from app.models.subscription import Subscription, SubscriptionStatus
from app.models.user import User, UserRole


def _add_months(dt: datetime, months: int) -> datetime:
    total_months = (dt.month - 1) + months
    year = dt.year + total_months // 12
    month = (total_months % 12) + 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


async def activate_subscription_manually(
    db: AsyncSession,
    *,
    admin_email: str,
    plan_code: str,
    billing_cycle: str,
    seats: int | None,
    operator: str,
    reason: str,
) -> tuple[Subscription, AuditLog]:
    """
    Manually activates a non-internal organization's pending_payment subscription
    whose Tier-1 admin email is verified, and writes an audit log in the same transaction.
    Raises ValueError with a clear refusal message for any invalid state or input.
    """
    if not isinstance(operator, str) or not operator.strip():
        raise ValueError("Operator name is required.")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("Activation reason is required.")
    if not isinstance(admin_email, str) or not admin_email.strip():
        raise ValueError("Admin email is required.")

    quote = calculate_plan_quote(plan_code, billing_cycle, seats=seats)

    norm_email = admin_email.strip().lower()
    user = (
        await db.execute(select(User).where(func.lower(User.email) == norm_email))
    ).scalar_one_or_none()
    if user is None:
        raise ValueError(f"No user found with email '{norm_email}'.")

    is_admin = user.access_level == 1 or user.role == UserRole.ADMIN
    if not is_admin:
        raise ValueError(f"User '{norm_email}' is not a Tier-1 admin.")
    if not user.is_active:
        raise ValueError(f"Admin '{norm_email}' is not active.")
    if not user.is_email_verified:
        raise ValueError(f"Admin email '{norm_email}' is not verified.")

    org = (
        await db.execute(select(Organization).where(Organization.id == user.organization_id))
    ).scalar_one_or_none()
    if org is None:
        raise ValueError("Organization not found.")
    if org.is_internal:
        raise ValueError(
            f"Organization '{org.name}' (id={org.id}) is internal and cannot be manually activated."
        )

    sub = (
        await db.execute(
            select(Subscription)
            .where(Subscription.organization_id == org.id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if sub is None:
        raise ValueError(f"Organization '{org.name}' (id={org.id}) has no subscription record.")
    if sub.status != SubscriptionStatus.PENDING_PAYMENT.value:
        raise ValueError(
            f"Subscription for '{org.name}' is '{sub.status}'; "
            "only 'pending_payment' subscriptions can be manually activated."
        )

    now = datetime.now(UTC)
    months = BILLING_CYCLES[quote.billing_cycle].months
    period_end = _add_months(now, months)

    sub.status = SubscriptionStatus.ACTIVE.value
    sub.plan_code = quote.plan_code
    sub.billing_cycle = quote.billing_cycle
    sub.seat_limit = quote.seat_limit
    sub.current_period_start = now
    sub.current_period_end = period_end

    audit = AuditLog(
        organization_id=org.id,
        action="manual_subscription_activation",
        operator=operator.strip(),
        reason=reason.strip(),
        details={
            "admin_email": user.email,
            "plan_code": quote.plan_code,
            "billing_cycle": quote.billing_cycle,
            "seat_limit": quote.seat_limit,
            "total_price_paise": quote.total_price_paise,
            "period_start": now.isoformat(),
            "period_end": period_end.isoformat(),
        },
    )
    db.add(audit)
    await db.commit()
    await db.refresh(sub)
    await db.refresh(audit)
    return sub, audit
