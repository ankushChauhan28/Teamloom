from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, field_validator

from app.models.user import UserRole


class UserBase(BaseModel):
    email: EmailStr
    full_name: str

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        if isinstance(v, str):
            return v.strip().lower()
        return v


class UserUpdate(BaseModel):
    full_name: str | None = None
    designation: str | None = None


class UserReportsToUpdate(BaseModel):
    reports_to_id: int | None = None


class SubordinateInfo(BaseModel):
    id: int
    full_name: str
    designation: str | None = None


class UserDeactivateRequest(BaseModel):
    reassignments: dict[int, int | None] | None = None
    default_new_manager_id: int | None = None


class EmployeeCreate(BaseModel):
    full_name: str
    email: EmailStr
    reports_to_id: int | None = None
    designation: str | None = None
    access_level: int | None = 3

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        if isinstance(v, str):
            return v.strip().lower()
        return v


class EmployeeReinvite(BaseModel):
    full_name: str
    reports_to_id: int | None = None
    designation: str | None = None
    access_level: int | None = 3


class EmployeeCreateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str
    email: EmailStr
    employee_code: str
    role: UserRole
    access_level: int = 3
    reports_to_id: int | None = None
    designation: str | None = None
    is_active: bool = True
    is_email_verified: bool = False
    email_verified_at: datetime | None = None
    created_at: datetime
    delivery_queued: bool = False
    invitation_status: str = "PENDING"


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


class UserLogin(BaseModel):
    identifier: str
    password: str
    mode: Literal["admin", "employee"]


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    must_change_password: bool = False
    user: "UserRead | None" = None


class TokenRefresh(BaseModel):
    refresh_token: str


class TokenData(BaseModel):
    email: str | None = None
    role: UserRole | None = None
    access_level: int | None = None

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, v: str | None) -> str | None:
        if isinstance(v, str):
            return v.strip().lower()
        return v


class UserRead(UserBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    role: UserRole
    access_level: int = 3
    effective_tier: int = 3
    direct_reports_ids: list[int] = []
    reports_to_id: int | None = None
    designation: str | None = None
    employee_code: str | None = None
    is_email_verified: bool = False
    email_verified_at: datetime | None = None
    must_change_password: bool = False
    is_active: bool = True
    created_at: datetime
    invitation_status: str = "ACTIVE"
    subscription_status: str | None = None
    is_internal: bool = False


UserResponse = UserRead


# Self-Serve Signup Schemas (Slice 4c)
class SignupRequest(BaseModel):
    company_name: str
    full_name: str
    email: EmailStr
    password: str

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        if isinstance(v, str):
            return v.strip().lower()
        return v

    @field_validator("company_name", "full_name")
    @classmethod
    def strip_and_validate_non_empty(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("Field cannot be empty or contain only whitespace.")
        return stripped


class SignupResponse(BaseModel):
    message: str = "Signup successful. Please check your email to verify your account."


# Email Verification Schemas
class EmailVerificationRequest(BaseModel):
    token: str


class EmailVerificationResponse(BaseModel):
    message: str
    email: EmailStr | None = None
    is_verified: bool = True


class ResendVerificationRequest(BaseModel):
    email: EmailStr

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        if isinstance(v, str):
            return v.strip().lower()
        return v


class ResendVerificationResponse(BaseModel):
    message: str = "If an unverified account exists for this email, a verification link has been sent."


class ResendInviteResponse(BaseModel):
    message: str = "Invitation resent."
    delivery_queued: bool = True


class RevokeInviteResponse(BaseModel):
    message: str = "Invitation revoked."


class SendPasswordResetResponse(BaseModel):
    message: str = "Password reset link sent."
    delivery_queued: bool = True


class AcceptInviteRequest(BaseModel):
    token: str
    password: str


class AcceptInviteResponse(BaseModel):
    message: str = "Account activated. You may now log in."


class ForgotPasswordRequest(BaseModel):
    email: EmailStr

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        if isinstance(v, str):
            return v.strip().lower()
        return v


class ForgotPasswordResponse(BaseModel):
    message: str = "If an account with that email exists, a password reset link has been sent."


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


class ResetPasswordResponse(BaseModel):
    message: str = "Password has been reset. Please log in."
