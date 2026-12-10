"""
Pydantic schemas for User models.
"""
from datetime import datetime
from typing import Optional
from uuid import UUID
from pydantic import BaseModel, EmailStr, Field, ConfigDict, model_validator
from app.core.passwords import PasswordPolicyError, validate_password
from app.schemas._types import NonBlankName, PersonName, PhoneNumberStr
from app.core.time import UTCDatetime


# Base schemas
class UserBase(BaseModel):
    """Base user schema with common fields."""
    email: EmailStr
    full_name: Optional[str] = None
    company_name: Optional[str] = None
    phone_number: Optional[str] = None
    bio: Optional[str] = None
    timezone: str = "UTC"
    language: str = "en"


class UserCreate(UserBase):
    """Schema for creating a new user."""
    password: str = Field(..., min_length=8, description="Password must be at least 8 characters")


class UserUpdate(BaseModel):
    """Schema for updating user information."""
    #: Optional, so it may be omitted — but a name that is *sent* must have
    #: something in it. A blank one leaves the account menu and every "signed
    #: in as" line rendering nothing.
    full_name: Optional[PersonName] = None
    company_name: Optional[str] = None
    #: The user's own number. `null` clears it; anything else must be a
    #: real number (see PhoneNumberStr).
    phone_number: Optional[PhoneNumberStr] = None
    bio: Optional[str] = None
    avatar_url: Optional[str] = None
    timezone: Optional[str] = None
    language: Optional[str] = None
    #: Newsletters and product updates (opt-in). Account emails are unaffected.
    marketing_opt_in: Optional[bool] = None


class PasswordChange(BaseModel):
    """Schema for changing the current user's password.

    Backs ``POST /users/me/change-password``. Registration, reset and forgot all
    run the shared policy in ``app.core.passwords``; this path only checked
    ``min_length=8``, so a password the sign-up form would have refused —
    ``password123`` — could be set from Settings. It also skipped the 72-byte
    bcrypt ceiling, which silently truncates rather than erroring.

    (``schemas.auth.ChangePasswordRequest`` carries the same validator but is
    not wired to any route; this is the schema the endpoint actually uses.)
    """
    # Optional so social-login users (no existing password) can set one.
    current_password: Optional[str] = None
    new_password: str = Field(..., min_length=8, description="New password (min 8 chars)")

    @model_validator(mode="after")
    def _check_password(self):
        try:
            validate_password(self.new_password)
        except PasswordPolicyError as e:
            raise ValueError(str(e)) from e
        return self


class EmailChangeRequest(BaseModel):
    """Ask for a code to be sent to the address the account should move to."""
    new_email: EmailStr
    #: Required when the account has a password. Someone at an unlocked laptop
    #: must not be able to move the account to an address of their own.
    current_password: Optional[str] = None


class EmailChangeConfirm(BaseModel):
    """Submit the code that was sent to the new address."""
    new_email: EmailStr
    code: str = Field(..., min_length=4, max_length=12)


class DeactivationVerify(BaseModel):
    """Prove it is the account holder before the deactivation is confirmed.

    An account with a password sends ``password``; one that only signs in with
    Google or Apple sends the ``code`` emailed to it.
    """
    password: Optional[str] = Field(None, max_length=256)
    code: Optional[str] = Field(None, min_length=4, max_length=12)


class DeactivationTerms(BaseModel):
    """What the account holder is shown, and must accept, before deactivating."""
    #: Hand back with the confirmation. Short-lived.
    deactivation_token: str
    retention_days: int
    #: When the account would be permanently deleted if deactivated now.
    deletion_date: UTCDatetime
    support_email: str


class DeactivationConfirm(BaseModel):
    deactivation_token: str


class DeactivationResult(BaseModel):
    deactivated_at: UTCDatetime
    deletion_date: UTCDatetime
    retention_days: int
    support_email: str


class UserInDB(UserBase):
    """User schema as stored in database."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    avatar_url: Optional[str] = None
    is_active: bool
    is_verified: bool
    #: Only used to show the Admin link; the admin API checks the flag itself.
    is_platform_admin: bool = False
    has_password: bool = True
    email_verified_at: Optional[UTCDatetime] = None
    last_login_at: Optional[UTCDatetime] = None
    #: Receives newsletters and product updates.
    marketing_opt_in: bool = False
    created_at: UTCDatetime
    updated_at: UTCDatetime


class UserResponse(UserInDB):
    """User schema for API responses."""
    pass


# Organization schemas
class OrganizationBase(BaseModel):
    """Base organization schema."""
    name: str
    slug: str
    plan_type: str = "starter"
    billing_email: Optional[str] = None


class OrganizationCreate(BaseModel):
    """Schema for creating an organization."""
    name: str
    slug: str


class OrganizationUpdate(BaseModel):
    """Schema for updating an organization."""
    #: The workspace switcher and every page header render this, so a blank
    #: value leaves the user with an unnamed workspace they cannot tell apart
    #: from another. Onboarding's company step was fixed for the same reason;
    #: this is the other route to the same field.
    name: Optional[NonBlankName] = None
    billing_email: Optional[str] = None
    settings: Optional[dict] = None


class OrganizationInDB(OrganizationBase):
    """Organization schema as stored in database."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    owner_id: UUID
    is_active: bool
    settings: dict
    created_at: UTCDatetime
    updated_at: UTCDatetime


class OrganizationResponse(OrganizationInDB):
    """Organization schema for API responses."""
    pass


# Organization Member schemas
class OrganizationMemberBase(BaseModel):
    """Base organization member schema."""
    role: str = "member"
    permissions: dict = {}


class OrganizationMemberCreate(BaseModel):
    """Schema for adding a member to organization."""
    user_id: UUID
    role: str = "member"
    permissions: dict = {}


class OrganizationMemberUpdate(BaseModel):
    """Schema for updating member role/permissions."""
    role: Optional[str] = None
    permissions: Optional[dict] = None


class OrganizationMemberInDB(OrganizationMemberBase):
    """Organization member schema as stored in database."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    organization_id: UUID
    user_id: UUID
    invited_by: Optional[UUID] = None
    joined_at: UTCDatetime
    created_at: UTCDatetime


class OrganizationMemberResponse(OrganizationMemberInDB):
    """Organization member schema for API responses."""
    user: Optional[UserResponse] = None


# API Key schemas
class ApiKeyBase(BaseModel):
    """
    Base API key schema.

    `name` is a plain `str` here on purpose: the response models inherit this
    class, and an *input* constraint on a response model is applied to rows
    coming out of the database. A row that predates the constraint would then
    fail validation on the way out and 500 the whole list endpoint — punishing
    the reader for what the writer was allowed to store. The constraint belongs
    on the create/update schemas below, which is where the writing happens.
    """
    name: str = Field(...)
    #: Permissions this key may exercise. Empty means "everything the minting
    #: user's role allows", minus the escalation set ``API_KEY_FORBIDDEN``.
    scopes: list[str] = []


class ApiKeyCreate(ApiKeyBase):
    """Schema for creating an API key."""
    name: NonBlankName = Field(...)
    expires_at: Optional[UTCDatetime] = None


class ApiKeyUpdate(BaseModel):
    """Schema for updating an API key.

    The secret is not updatable — rotating it is ``POST /{id}/regenerate``,
    which is a different act with a different consequence for callers.
    """
    name: Optional[NonBlankName] = Field(default=None)
    is_active: Optional[bool] = None
    scopes: Optional[list[str]] = None
    expires_at: Optional[UTCDatetime] = None


class ApiKeyInDB(ApiKeyBase):
    """API key schema as stored in database."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    organization_id: UUID
    key_prefix: str
    is_active: bool
    last_used_at: Optional[UTCDatetime] = None
    expires_at: Optional[UTCDatetime] = None
    created_at: UTCDatetime
    updated_at: UTCDatetime


class ApiKeyResponse(ApiKeyInDB):
    """API key schema for API responses."""
    pass


class ApiKeyCreateResponse(ApiKeyResponse):
    """API key schema with full key (only returned on creation)."""
    key: str  # Full API key, only shown once
