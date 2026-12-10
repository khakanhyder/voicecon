"""
User, Organization, and Authentication models.
"""
import uuid
from datetime import datetime
from typing import List, Optional
from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, Text, ForeignKey, JSON, Uuid, text
from sqlalchemy.orm import relationship, Mapped, mapped_column

from app.database import Base


class User(Base):
    """User account model."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    # Nullable: social-login (Google/Apple) users have no local password.
    hashed_password: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    # Auth provider: "email" (password), "google", "apple". A user may have both
    # a password and a linked social account (linked by verified email).
    auth_provider: Mapped[str] = mapped_column(String(20), default="email", nullable=False)
    # Stable per-provider subject id (Google `sub`, Apple `sub`). Used to look up
    # a returning social user even if their email changes.
    google_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    apple_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, index=True)
    full_name: Mapped[Optional[str]] = mapped_column(String(255))
    company_name: Mapped[Optional[str]] = mapped_column(String(255))
    phone_number: Mapped[Optional[str]] = mapped_column(String(50))
    bio: Mapped[Optional[str]] = mapped_column(Text)
    avatar_url: Mapped[Optional[str]] = mapped_column(Text)
    timezone: Mapped[str] = mapped_column(String(100), default="UTC")
    language: Mapped[str] = mapped_column(String(10), default="en")

    # Status flags
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    #: Voicecon staff with access to the platform admin dashboard. Entirely
    #: separate from workspace roles (``OrganizationMember.role``): a workspace
    #: owner is not a platform admin, and a platform admin gains nothing inside
    #: a workspace they are not a member of.
    is_platform_admin: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, server_default="false"
    )
    #: Access to the blog section of the staff console, for people who are not
    #: platform admins: ``editor`` (write and publish) or ``viewer`` (read
    #: only). NULL for everyone else. A platform admin needs no role here —
    #: they can do everything a blog editor can. See app.core.admin.
    blog_role: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)

    # Bumped to invalidate every token already issued for this account.
    #
    # JWTs are self-contained: once signed, the server has no say in whether one
    # is still good. That meant logout did nothing, and — worse — a password
    # reset did nothing either. Someone who had been phished could change their
    # password and the attacker kept a valid refresh token for another 30 days,
    # which is the opposite of what every user expects that action to do.
    #
    # Every token carries this number as a `tv` claim, checked on each request
    # and on refresh. Incrementing it is therefore "sign out everywhere", and it
    # is what logout, password change and password reset all now do.
    #
    # Cheap by design: one integer on a row already loaded to authenticate the
    # request, so revocation costs no extra query and no shared denylist.
    token_version: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False, server_default="0"
    )

    # The workspace this user is currently working inside. A user may belong to
    # several organizations; this is the one their API calls resolve to until
    # they switch (see app.core.workspace).
    #
    # Deliberately *not* a database foreign key. organizations.owner_id already
    # points at users, so an FK here would close a users ↔ organizations cycle,
    # which forces create/drop to go through ALTER TABLE and turns teardown into
    # a lock fight. It buys nothing either: this is a soft pointer, and every
    # request re-checks it against organization_members — a stronger guarantee
    # than referential integrity, since it also catches a revoked membership.
    # A stale or dangling value simply falls back to the default workspace.
    active_organization_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True), nullable=True, index=True
    )

    # Timestamps
    email_verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Newsletter and product-update emails. Opt-in only: false until the user
    # ticks the box at sign-up or turns it on in Settings, and every newsletter
    # carries a one-click unsubscribe link that turns it back off. Account and
    # billing emails are not affected by it.
    marketing_opt_in: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    marketing_opt_in_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    marketing_opt_out_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_login_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )
    # Account lifecycle. Three states beyond "active":
    #
    #   disabled     is_active False, nothing else set — an admin switched the
    #                account off. Never deleted automatically.
    #   deactivated  ``deactivated_at`` set — the customer closed their own
    #                account. Recoverable by support until
    #                ``deletion_scheduled_at``, then permanently deleted.
    #   deleted      ``deleted_at`` set — permanently deleted. The row remains
    #                as an anonymous tombstone (see services/account_deletion)
    #                and the email address is free to register again.
    deactivated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    deletion_scheduled_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True, index=True
    )
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Relationships
    organizations: Mapped[List["OrganizationMember"]] = relationship(
        "OrganizationMember",
        foreign_keys="[OrganizationMember.user_id]",
        back_populates="user",
        cascade="all, delete-orphan"
    )
    api_keys: Mapped[List["ApiKey"]] = relationship(
        "ApiKey", back_populates="user", cascade="all, delete-orphan"
    )
    agents: Mapped[List["Agent"]] = relationship(
        "Agent", back_populates="user", cascade="all, delete-orphan"
    )
    calls: Mapped[List["Call"]] = relationship(
        "Call", back_populates="user", cascade="all, delete-orphan"
    )

    @property
    def has_password(self) -> bool:
        """False for an account that has only ever signed in with Google or
        Apple. Lets the UI ask for a password only where there is one."""
        return bool(self.hashed_password)

    def __repr__(self) -> str:
        return f"<User(id={self.id}, email={self.email})>"


class Organization(Base):
    """Organization/Workspace model."""

    __tablename__ = "organizations"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )

    # Plan and billing
    plan_type: Mapped[str] = mapped_column(
        String(50), default="starter"
    )  # starter, professional, business, enterprise
    billing_email: Mapped[Optional[str]] = mapped_column(String(255))

    # Status
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    # Set when this workspace was switched off because its owner deactivated
    # their account, as opposed to being deleted on its own. It is how
    # reactivating the account knows which workspaces to bring back.
    owner_deactivated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Settings (JSONB for flexibility)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    # One person cannot own two active workspaces with the same name. Not a
    # global rule: another owner may use the same name. Case-insensitive, and a
    # deactivated (deleted) workspace frees its name. See migration 0034.
    __table_args__ = (
        Index(
            "uq_organizations_owner_name_active",
            "owner_id",
            text("lower(trim(name))"),
            unique=True,
            postgresql_where=text("is_active"),
            sqlite_where=text("is_active"),
        ),
    )

    # Relationships
    owner: Mapped["User"] = relationship("User", foreign_keys=[owner_id])
    members: Mapped[List["OrganizationMember"]] = relationship(
        "OrganizationMember", back_populates="organization", cascade="all, delete-orphan"
    )
    agents: Mapped[List["Agent"]] = relationship(
        "Agent", back_populates="organization", cascade="all, delete-orphan"
    )
    calls: Mapped[List["Call"]] = relationship(
        "Call", back_populates="organization", cascade="all, delete-orphan"
    )

    def __repr__(self) -> str:
        return f"<Organization(id={self.id}, name={self.name})>"


class OrganizationMember(Base):
    """Organization membership model."""

    __tablename__ = "organization_members"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )

    # Role: owner, admin, member, viewer
    role: Mapped[str] = mapped_column(String(50), default="member")

    # Fine-grained permissions (JSONB for flexibility)
    permissions: Mapped[dict] = mapped_column(JSON, default=dict)

    # Invitation tracking
    invited_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id")
    )
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    # Relationships
    organization: Mapped["Organization"] = relationship(
        "Organization", back_populates="members"
    )
    user: Mapped["User"] = relationship("User", foreign_keys=[user_id], back_populates="organizations")
    inviter: Mapped[Optional["User"]] = relationship("User", foreign_keys=[invited_by])

    def __repr__(self) -> str:
        return f"<OrganizationMember(org={self.organization_id}, user={self.user_id}, role={self.role})>"


class ApiKey(Base):
    """API Key for programmatic access."""

    __tablename__ = "api_keys"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    organization_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    # For display (e.g. "vcon_abc...") and as the indexed lookup hint during
    # authentication. Not unique: 7 secret chars can collide, and the
    # authenticator hash-checks every candidate, so a collision must not block
    # key creation. See migration 0014_api_key_prefix_idx.
    key_prefix: Mapped[str] = mapped_column(
        String(20), nullable=False, index=True
    )

    # Permissions/scopes
    scopes: Mapped[List[str]] = mapped_column(JSON, default=list)

    # Status
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    # Timestamps
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    # Relationships
    user: Mapped["User"] = relationship("User", back_populates="api_keys")
    organization: Mapped["Organization"] = relationship("Organization")

    def __repr__(self) -> str:
        return f"<ApiKey(id={self.id}, name={self.name}, prefix={self.key_prefix})>"


# Forward references for relationships (will be defined in other model files)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.models.agent import Agent
    from app.models.call import Call
