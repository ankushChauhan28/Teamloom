import enum

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class SubscriptionStatus(str, enum.Enum):
    PENDING_PAYMENT = "pending_payment"
    ACTIVE = "active"
    PAST_DUE = "past_due"
    READ_ONLY = "read_only"
    CANCEL_AT_PERIOD_END = "cancel_at_period_end"
    DELETED = "deleted"


class Subscription(Base):
    __tablename__ = "subscriptions"

    id = Column(Integer, primary_key=True, index=True)
    organization_id = Column(
        Integer,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    status = Column(
        String(50),
        CheckConstraint(
            "status IN ('pending_payment', 'active', 'past_due', 'read_only', 'cancel_at_period_end', 'deleted')",
            name="check_subscription_status",
        ),
        default=SubscriptionStatus.PENDING_PAYMENT.value,
        nullable=False,
        index=True,
    )
    plan_code = Column(String(50), nullable=True, default=None)
    billing_cycle = Column(String(20), nullable=True, default=None)
    seat_limit = Column(Integer, nullable=True, default=None)
    current_period_start = Column(DateTime(timezone=True), nullable=True, default=None)
    current_period_end = Column(DateTime(timezone=True), nullable=True, default=None)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    organization = relationship("Organization", back_populates="subscription")
