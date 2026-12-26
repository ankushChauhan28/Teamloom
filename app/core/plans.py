"""
Subscription plan catalog and integer-paise pricing helpers.

Dummy test-mode prices are sourced from TEAMLOOM_SAAS_REQUIREMENTS.md (Section 4).
All monetary amounts are stored and calculated in integer paise (no floats).
"""

from dataclasses import dataclass

CUSTOM_PLAN_CODE = "custom"
CUSTOM_MIN_SEATS = 1
CUSTOM_MAX_SEATS = 500
CUSTOM_MONTHLY_RATE_PAISE_PER_SEAT = 10_000  # 100 INR/seat/month


@dataclass(frozen=True)
class BillingCycleConfig:
    code: str
    months: int
    discount_percent: int


@dataclass(frozen=True)
class FixedPlanConfig:
    code: str
    seat_limit: int
    monthly_price_paise: int


@dataclass(frozen=True)
class PlanQuote:
    plan_code: str
    billing_cycle: str
    seat_limit: int
    total_price_paise: int


BILLING_CYCLES: dict[str, BillingCycleConfig] = {
    "monthly": BillingCycleConfig(code="monthly", months=1, discount_percent=0),
    "quarterly": BillingCycleConfig(code="quarterly", months=3, discount_percent=10),
    "yearly": BillingCycleConfig(code="yearly", months=12, discount_percent=20),
}

FIXED_PLANS: dict[str, FixedPlanConfig] = {
    "starter": FixedPlanConfig(
        code="starter",
        seat_limit=20,
        monthly_price_paise=150_000,  # 1,500 INR/month
    ),
    "growth": FixedPlanConfig(
        code="growth",
        seat_limit=50,
        monthly_price_paise=350_000,  # 3,500 INR/month
    ),
    "business": FixedPlanConfig(
        code="business",
        seat_limit=100,
        monthly_price_paise=600_000,  # 6,000 INR/month
    ),
}


def calculate_plan_quote(
    plan_code: str,
    billing_cycle: str,
    seats: int | None = None,
) -> PlanQuote:
    """
    Calculates the seat limit and total price in integer paise for a plan and billing cycle.

    Raises ValueError for invalid plan codes, billing cycles, or seat counts.
    """
    if not isinstance(plan_code, str) or not plan_code.strip():
        raise ValueError("Invalid plan code.")
    if not isinstance(billing_cycle, str) or not billing_cycle.strip():
        raise ValueError("Invalid billing cycle.")

    norm_plan = plan_code.strip().lower()
    norm_cycle = billing_cycle.strip().lower()

    cycle_cfg = BILLING_CYCLES.get(norm_cycle)
    if cycle_cfg is None:
        raise ValueError(f"Unsupported billing cycle: '{billing_cycle}'.")

    discount_numerator = 100 - cycle_cfg.discount_percent

    if norm_plan == CUSTOM_PLAN_CODE:
        if seats is None or isinstance(seats, bool) or not isinstance(seats, int):
            raise ValueError("Custom plan requires an integer seat count.")
        if seats < CUSTOM_MIN_SEATS or seats > CUSTOM_MAX_SEATS:
            raise ValueError(
                f"Custom plan seats must be between {CUSTOM_MIN_SEATS} and {CUSTOM_MAX_SEATS}."
            )
        base_paise = seats * CUSTOM_MONTHLY_RATE_PAISE_PER_SEAT * cycle_cfg.months
        total_paise = (base_paise * discount_numerator) // 100
        return PlanQuote(
            plan_code=CUSTOM_PLAN_CODE,
            billing_cycle=norm_cycle,
            seat_limit=seats,
            total_price_paise=total_paise,
        )

    plan_cfg = FIXED_PLANS.get(norm_plan)
    if plan_cfg is None:
        raise ValueError(f"Unsupported plan code: '{plan_code}'.")

    if seats is not None:
        raise ValueError("Seat count can only be specified for the custom plan.")

    base_paise = plan_cfg.monthly_price_paise * cycle_cfg.months
    total_paise = (base_paise * discount_numerator) // 100
    return PlanQuote(
        plan_code=plan_cfg.code,
        billing_cycle=norm_cycle,
        seat_limit=plan_cfg.seat_limit,
        total_price_paise=total_paise,
    )
