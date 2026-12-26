"""
Operator CLI script to manually activate a pending_payment organization subscription.

Docker Compose usage:
    docker compose exec app python scripts/activate_subscription.py \
        --email admin@company.com \
        --plan growth \
        --cycle monthly \
        --operator "Ankush" \
        --reason "Manual UPI payment verified (ref #12345)"

For custom plan:
    docker compose exec app python scripts/activate_subscription.py \
        --email admin@company.com \
        --plan custom \
        --cycle quarterly \
        --seats 35 \
        --operator "Ankush" \
        --reason "Manual bank transfer verified"
"""

import argparse
import asyncio
import os
import sys

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import app.models  # noqa: F401 - Register all SQLAlchemy models
from app.db.base import AsyncSessionLocal
from app.services.subscription_service import activate_subscription_manually


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manually activate a pending_payment organization subscription."
    )
    parser.add_argument("--email", required=True, help="Verified Tier-1 admin email")
    parser.add_argument(
        "--plan",
        required=True,
        choices=["starter", "growth", "business", "custom"],
        help="Plan code",
    )
    parser.add_argument(
        "--cycle",
        required=True,
        choices=["monthly", "quarterly", "yearly"],
        help="Billing cycle",
    )
    parser.add_argument(
        "--seats",
        type=int,
        default=None,
        help="Seat count (required for custom plan, 1-500)",
    )
    parser.add_argument("--operator", required=True, help="Operator name for audit log")
    parser.add_argument("--reason", required=True, help="Reason for manual activation")
    return parser


async def _run(args: argparse.Namespace) -> int:
    async with AsyncSessionLocal() as db:
        try:
            sub, audit = await activate_subscription_manually(
                db,
                admin_email=args.email,
                plan_code=args.plan,
                billing_cycle=args.cycle,
                seats=args.seats,
                operator=args.operator,
                reason=args.reason,
            )
        except ValueError as exc:
            await db.rollback()
            print(f"[REFUSED] {exc}", file=sys.stderr)
            return 1
        except Exception as exc:
            await db.rollback()
            print(f"[ERROR] Unexpected error: {exc}", file=sys.stderr)
            return 1

    print(
        f"[ACTIVATED] org_id={sub.organization_id} status={sub.status} "
        f"plan={sub.plan_code} cycle={sub.billing_cycle} seats={sub.seat_limit} "
        f"period_end={sub.current_period_end.isoformat()} audit_id={audit.id}"
    )
    return 0


def main() -> None:
    parser = _build_parser()
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_run(args)))


if __name__ == "__main__":
    main()
