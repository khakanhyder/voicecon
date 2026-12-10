"""
The subscription lifecycle, end to end, against a real database.

Covers the journey a customer actually takes — trial → grace → expired, and
trial → paid — plus the two properties that make the reconciler safe to run on
a schedule: it is idempotent, and it never expires a paying customer over a
missed webhook.

Uses its own in-memory SQLite engine and session rather than the shared
``conftest`` fixtures, so these run without a Postgres test database.
"""

import uuid
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models.subscription import (
    SOURCE_STRIPE,
    SOURCE_TRIAL,
    STATUS_ACTIVE,
    STATUS_CANCELED,
    STATUS_EXPIRED,
    STATUS_GRACE,
    STATUS_PAST_DUE,
    STATUS_TRIALING,
    Subscription,
    SubscriptionEvent,
    SubscriptionPlan,
    TrialGrant,
)
from app.models.user import Organization, OrganizationMember, User
from app.api.v1.endpoints.billing import _trial_already_used, apply_paid_conversion
from app.services.billing import catalog
from app.services.billing.entitlements import (
    EntitlementService,
    TRIAL_GRACE_DAYS,
)
from app.services.billing.reconciler import reconcile_subscriptions

pytestmark = [pytest.mark.unit, pytest.mark.billing]



@pytest.fixture(autouse=True)
def quiet_wallet_notices(monkeypatch):
    """Trials draw on the wallet: capture its owner emails instead of sending them."""
    from app.services.billing import wallet_notices

    async def fake_notify(db, organization_id, **kwargs):
        return None

    monkeypatch.setattr(wallet_notices, "notify", fake_notify)

@pytest_asyncio.fixture
async def db() -> AsyncSession:
    """A throwaway SQLite database with the full schema."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session

    await engine.dispose()


@pytest_asyncio.fixture
async def org(db: AsyncSession) -> Organization:
    """An organization with an owner, so notices have somewhere to go."""
    user = User(
        email=f"owner-{uuid.uuid4().hex[:8]}@acme.test",
        hashed_password="x",
        full_name="Owner",
        is_active=True,
    )
    db.add(user)
    await db.flush()

    organization = Organization(
        name="Acme", slug=f"acme-{uuid.uuid4().hex[:8]}", owner_id=user.id
    )
    db.add(organization)
    await db.flush()

    db.add(
        OrganizationMember(
            organization_id=organization.id, user_id=user.id, role="owner"
        )
    )
    await db.commit()
    return organization


@pytest_asyncio.fixture
async def plan(db: AsyncSession) -> SubscriptionPlan:
    document = catalog.entitlements_for_plan("voice-ai")
    subscription_plan = SubscriptionPlan(
        slug="voice-ai",
        name="Voice AI",
        tier=2,
        stripe_product_id=f"prod_{uuid.uuid4().hex[:10]}",
        stripe_price_id=f"price_{uuid.uuid4().hex[:10]}",
        price_monthly=359,
        included_minutes=3000,
        included_calls=600,
        max_agents=5,
        max_phone_numbers=5,
        entitlements={
            "features": dict(document["features"]),
            "limits": dict(document["limits"]),
            "overage": dict(document["overage"]),
        },
        trial_days=7,
        is_trialable=True,
    )
    db.add(subscription_plan)
    await db.commit()
    return subscription_plan


async def make_trial(
    db: AsyncSession, org: Organization, plan: SubscriptionPlan, *, started_days_ago: int
) -> Subscription:
    """A trial that began `started_days_ago` days back, still marked trialing."""
    start = datetime.utcnow() - timedelta(days=started_days_ago)
    end = start + timedelta(days=plan.trial_days)
    subscription = Subscription(
        organization_id=org.id,
        plan_id=plan.id,
        status=STATUS_TRIALING,
        source=SOURCE_TRIAL,
        billing_period="monthly",
        current_period_start=start,
        current_period_end=end,
        trial_start=start,
        trial_end=end,
    )
    db.add(subscription)
    await db.commit()
    return subscription


async def event_types(db: AsyncSession, subscription_id: uuid.UUID) -> list[str]:
    result = await db.execute(
        select(SubscriptionEvent.event_type).where(
            SubscriptionEvent.subscription_id == subscription_id
        )
    )
    return [row[0] for row in result]


# ==================== Trial expiry ====================


class TestTrialExpiry:
    async def test_running_trial_is_left_alone(self, db, org, plan):
        subscription = await make_trial(db, org, plan, started_days_ago=2)

        await reconcile_subscriptions(db)
        await db.refresh(subscription)

        assert subscription.status == STATUS_TRIALING
        assert subscription.grace_period_end is None

    async def test_lapsed_trial_moves_to_grace(self, db, org, plan):
        subscription = await make_trial(db, org, plan, started_days_ago=8)

        report = await reconcile_subscriptions(db)
        await db.refresh(subscription)

        assert report.trials_to_grace == 1
        assert subscription.status == STATUS_GRACE
        assert subscription.grace_period_end is not None
        assert "trial_expired" in await event_types(db, subscription.id)

    async def test_grace_keeps_runtime_alive(self, db, org, plan):
        """A Friday expiry must not be a weekend outage."""
        subscription = await make_trial(db, org, plan, started_days_ago=8)
        await reconcile_subscriptions(db)

        ent = await EntitlementService().resolve(db, org.id, fresh=True)
        assert ent.status == STATUS_GRACE
        assert ent.is_live
        assert ent.has(catalog.INBOUND_CALLS)

    async def test_grace_runs_out_and_the_account_goes_read_only(self, db, org, plan):
        """A trial whose grace has also lapsed lands on `expired` in one pass.

        The transitions run in order within a single sweep, so a trial that has
        been dead for a while catches up immediately rather than needing one
        pass per stage — which matters after any downtime.
        """
        subscription = await make_trial(
            db, org, plan, started_days_ago=plan.trial_days + TRIAL_GRACE_DAYS + 1
        )

        report = await reconcile_subscriptions(db)
        await db.refresh(subscription)

        assert report.trials_to_grace == 1
        assert report.grace_to_expired == 1
        assert subscription.status == STATUS_EXPIRED
        assert subscription.expired_at is not None

        ent = await EntitlementService().resolve(db, org.id, fresh=True)
        assert ent.is_read_only
        assert not ent.has(catalog.INBOUND_CALLS)

        # And a second sweep leaves it exactly where it is.
        assert (await reconcile_subscriptions(db)).changed == 0

    async def test_grace_ends_on_a_later_pass_when_it_lapses_mid_window(
        self, db, org, plan
    ):
        """The ordinary path: grace is entered, then ends days later."""
        subscription = await make_trial(db, org, plan, started_days_ago=8)

        first = await reconcile_subscriptions(db)
        assert first.trials_to_grace == 1
        assert first.grace_to_expired == 0

        # Time passes and the cushion runs out.
        subscription.grace_period_end = datetime.utcnow() - timedelta(minutes=1)
        await db.commit()

        second = await reconcile_subscriptions(db)
        await db.refresh(subscription)

        assert second.grace_to_expired == 1
        assert subscription.status == STATUS_EXPIRED

    async def test_expiry_is_derived_before_the_reconciler_ever_runs(
        self, db, org, plan
    ):
        """The property the whole design rests on.

        The row still says ``trialing``; access must already be denied. This is
        what makes a dead scheduler a reporting problem rather than a free
        product.
        """
        subscription = await make_trial(
            db, org, plan, started_days_ago=plan.trial_days + TRIAL_GRACE_DAYS + 5
        )
        assert subscription.status == STATUS_TRIALING  # never reconciled

        ent = await EntitlementService().resolve(db, org.id, fresh=True)

        assert ent.status == STATUS_EXPIRED
        assert not ent.is_live
        assert ent.stored_status == STATUS_TRIALING

    async def test_reconciler_is_idempotent(self, db, org, plan):
        """Running twice must change nothing the second time.

        It runs every 15 minutes and may run in several workers at once, so a
        second pass duplicating events would mean duplicate emails.
        """
        subscription = await make_trial(db, org, plan, started_days_ago=8)

        first = await reconcile_subscriptions(db)
        events_after_first = await event_types(db, subscription.id)

        second = await reconcile_subscriptions(db)
        events_after_second = await event_types(db, subscription.id)

        assert first.changed == 1
        assert second.changed == 0
        assert events_after_first == events_after_second

    async def test_notices_send_once_per_threshold(self, db, org, plan):
        """96 reconciler passes a day must not mean 96 emails."""
        await make_trial(db, org, plan, started_days_ago=6)  # 1 day left

        first = await reconcile_subscriptions(db)
        second = await reconcile_subscriptions(db)

        assert first.notices_sent == 1
        assert second.notices_sent == 0


# ==================== Paying customers ====================


class TestPayingCustomers:
    async def test_active_subscription_past_period_end_is_not_expired(
        self, db, org, plan
    ):
        """Fail open for payers: a missed webhook must not lock anyone out."""
        subscription = Subscription(
            organization_id=org.id,
            plan_id=plan.id,
            status=STATUS_ACTIVE,
            source=SOURCE_STRIPE,
            stripe_subscription_id=f"sub_{uuid.uuid4().hex[:10]}",
            stripe_customer_id="cus_x",
            billing_period="monthly",
            current_period_start=datetime.utcnow() - timedelta(days=40),
            current_period_end=datetime.utcnow() - timedelta(days=10),
        )
        db.add(subscription)
        await db.commit()

        report = await reconcile_subscriptions(db)
        await db.refresh(subscription)

        assert subscription.status == STATUS_ACTIVE
        assert report.stale_active == 1  # flagged for investigation, not expired

        ent = await EntitlementService().resolve(db, org.id, fresh=True)
        assert ent.is_live

    async def test_past_due_survives_dunning_then_expires(self, db, org, plan):
        subscription = Subscription(
            organization_id=org.id,
            plan_id=plan.id,
            status=STATUS_PAST_DUE,
            source=SOURCE_STRIPE,
            stripe_subscription_id=f"sub_{uuid.uuid4().hex[:10]}",
            stripe_customer_id="cus_x",
            billing_period="monthly",
            current_period_start=datetime.utcnow() - timedelta(days=10),
            current_period_end=datetime.utcnow() + timedelta(days=20),
            grace_period_end=datetime.utcnow() + timedelta(days=3),
        )
        db.add(subscription)
        await db.commit()

        await reconcile_subscriptions(db)
        await db.refresh(subscription)
        assert subscription.status == STATUS_PAST_DUE

        ent = await EntitlementService().resolve(db, org.id, fresh=True)
        assert ent.is_live  # Stripe is still retrying the card

        # Dunning exhausted.
        subscription.grace_period_end = datetime.utcnow() - timedelta(hours=1)
        await db.commit()

        report = await reconcile_subscriptions(db)
        await db.refresh(subscription)
        assert report.past_due_to_expired == 1
        assert subscription.status == STATUS_EXPIRED

    async def test_cancelled_keeps_access_until_the_period_ends(self, db, org, plan):
        subscription = Subscription(
            organization_id=org.id,
            plan_id=plan.id,
            status=STATUS_CANCELED,
            source=SOURCE_STRIPE,
            stripe_subscription_id=f"sub_{uuid.uuid4().hex[:10]}",
            stripe_customer_id="cus_x",
            billing_period="monthly",
            current_period_start=datetime.utcnow() - timedelta(days=5),
            current_period_end=datetime.utcnow() + timedelta(days=25),
            canceled_at=datetime.utcnow(),
            cancel_at_period_end=True,
        )
        db.add(subscription)
        await db.commit()

        await reconcile_subscriptions(db)
        ent = await EntitlementService().resolve(db, org.id, fresh=True)

        assert ent.is_live
        assert ent.cancel_at_period_end


# ==================== Entitlement resolution ====================


class TestResolution:
    async def test_no_subscription_means_no_access(self, db, org):
        ent = await EntitlementService().resolve(db, org.id, fresh=True)

        assert ent.status == STATUS_EXPIRED
        assert not ent.has_subscription
        assert ent.is_read_only

    async def test_trial_gets_trial_limits_not_plan_limits(self, db, org, plan):
        """Trialling the top plan must not hand out the top plan's allowance."""
        await make_trial(db, org, plan, started_days_ago=1)

        ent = await EntitlementService().resolve(db, org.id, fresh=True)

        assert ent.is_trial
        assert ent.plan_slug == "voice-ai"
        # Every feature, but the trial's own consumption caps.
        assert ent.has(catalog.LEAD_SCORING)
        assert ent.limit(catalog.LIMIT_MINUTES) == (
            catalog.TRIAL_ENTITLEMENTS["limits"][catalog.LIMIT_MINUTES]
        )
        assert ent.limit(catalog.LIMIT_MINUTES) < plan.included_minutes
        assert ent.overage_allowed is False

    async def test_paid_plan_gets_the_plan_document(self, db, org, plan):
        subscription = Subscription(
            organization_id=org.id,
            plan_id=plan.id,
            status=STATUS_ACTIVE,
            source=SOURCE_STRIPE,
            stripe_subscription_id=f"sub_{uuid.uuid4().hex[:10]}",
            stripe_customer_id="cus_x",
            billing_period="monthly",
            current_period_start=datetime.utcnow(),
            current_period_end=datetime.utcnow() + timedelta(days=30),
        )
        db.add(subscription)
        await db.commit()

        ent = await EntitlementService().resolve(db, org.id, fresh=True)

        # The plan's own stored document, not the trial's — read from the row
        # so retuning a plan's capacity does not turn this red.
        limits = plan.entitlements["limits"]
        assert ent.limit(catalog.LIMIT_MINUTES) == limits[catalog.LIMIT_MINUTES]
        assert ent.limit(catalog.LIMIT_AGENTS) == limits[catalog.LIMIT_AGENTS]
        assert ent.overage_allowed is True

    async def test_usage_counters_feed_the_quota_check(self, db, org, plan):
        """The per-period counters are the input to every quota question.

        Calls are still counted for reporting but no longer capped; minutes
        and emails are the allowances that read the same counters.
        """
        subscription = await make_trial(db, org, plan, started_days_ago=1)
        subscription.current_period_calls = 500
        subscription.current_period_emails = catalog.TRIAL_ENTITLEMENTS["limits"][
            catalog.LIMIT_EMAILS
        ]
        await db.commit()

        ent = await EntitlementService().resolve(db, org.id, fresh=True)

        assert ent.used(catalog.LIMIT_CALLS) == 500
        # Five hundred calls never stops a trial: calls are not an allowance.
        assert catalog.LIMIT_CALLS not in ent.limits
        assert ent.within(catalog.LIMIT_MINUTES)
        # A limit that exists is enforced through the same path.
        assert not ent.within(catalog.LIMIT_EMAILS)

    async def test_runtime_check_lets_a_trial_keep_taking_calls(self, db, org, plan):
        """Call count never stops a trial: only its credit, its card or its end."""
        from app.services.billing import wallet as wallet_service

        subscription = await make_trial(db, org, plan, started_days_ago=1)
        subscription.current_period_calls = 10_000
        subscription.current_period_minutes = 5
        await wallet_service.grant_free_credit(db, org.id)
        wallet = await wallet_service.get_wallet(db, org.id, create=True)
        wallet.stripe_payment_method_id = "pm_saved"
        await db.commit()

        service = EntitlementService()
        service.invalidate(org.id)
        allowed, reason = await service.check_runtime(
            db, org.id, catalog.INBOUND_CALLS
        )

        assert allowed is True
        assert reason is None

    async def test_runtime_check_stops_a_trial_without_a_card(self, db, org, plan):
        """Trial calls are paid from free credit, and only once a card is saved."""
        from app.services.billing import wallet as wallet_service

        await make_trial(db, org, plan, started_days_ago=1)
        await wallet_service.grant_free_credit(db, org.id)
        await db.commit()

        service = EntitlementService()
        service.invalidate(org.id)
        allowed, reason = await service.check_runtime(
            db, org.id, catalog.INBOUND_CALLS
        )

        assert allowed is False
        assert reason == "card_required"

    async def test_runtime_check_blocks_an_expired_account(self, db, org, plan):
        await make_trial(
            db, org, plan, started_days_ago=plan.trial_days + TRIAL_GRACE_DAYS + 2
        )

        allowed, reason = await EntitlementService().check_runtime(
            db, org.id, catalog.INBOUND_CALLS
        )

        assert allowed is False
        assert reason == "subscription_expired"

    async def test_cache_is_invalidated_on_change(self, db, org, plan):
        service = EntitlementService()
        subscription = await make_trial(db, org, plan, started_days_ago=1)

        first = await service.resolve(db, org.id)
        assert first.is_trial

        subscription.status = STATUS_EXPIRED
        subscription.expired_at = datetime.utcnow()
        await db.commit()

        # Still cached...
        assert (await service.resolve(db, org.id)).is_trial
        # ...until told otherwise.
        service.invalidate(org.id)
        assert (await service.resolve(db, org.id)).status == STATUS_EXPIRED

    async def test_resource_counts_come_from_the_owning_tables(self, db, org, plan):
        from app.models.agent import Agent

        await make_trial(db, org, plan, started_days_ago=1)
        db.add(
            Agent(
                user_id=uuid.uuid4(),
                organization_id=org.id,
                name="Receptionist",
                system_prompt="Hello",
            )
        )
        await db.commit()

        counts = await EntitlementService().usage_snapshot(db, org.id)

        assert counts[catalog.LIMIT_AGENTS] == 1
        assert counts[catalog.LIMIT_TEAM_MEMBERS] == 1  # the owner
        assert counts[catalog.LIMIT_PHONE_NUMBERS] == 0


# ==================== One trial per account ====================


async def _make_user(db: AsyncSession, email: str) -> User:
    user = User(email=email, hashed_password="x", full_name="Someone", is_active=True)
    db.add(user)
    await db.flush()
    return user


async def _make_org(db: AsyncSession, owner: User) -> Organization:
    organization = Organization(
        name="Other", slug=f"other-{uuid.uuid4().hex[:8]}", owner_id=owner.id
    )
    db.add(organization)
    await db.flush()
    db.add(
        OrganizationMember(
            organization_id=organization.id, user_id=owner.id, role="owner"
        )
    )
    await db.commit()
    return organization


async def _grant(
    db: AsyncSession, organization: Organization, user: User
) -> TrialGrant:
    grant = TrialGrant(
        organization_id=organization.id,
        user_id=user.id,
        email_domain=user.email.split("@")[-1].lower(),
        granted_at=datetime.utcnow() - timedelta(days=30),
        expires_at=datetime.utcnow() - timedelta(days=23),
    )
    db.add(grant)
    await db.commit()
    return grant


class TestOneTrialPerAccount:
    """The free trial is once — and "once" has to survive the obvious dodges.

    Each test here is a way someone could otherwise get a second free week:
    coming back after theirs expired, bringing a colleague, or starting a fresh
    workspace. The rule is enforced in ``_trial_already_used``, which the trial
    endpoint consults before it creates anything.
    """

    async def test_a_first_time_workspace_may_start_one(self, db, org):
        owner = await db.get(User, org.owner_id)

        assert await _trial_already_used(db, owner, org.id) is None

    async def test_the_same_user_cannot_start_a_second_one(self, db, org):
        owner = await db.get(User, org.owner_id)
        await _grant(db, org, owner)

        assert await _trial_already_used(db, owner, org.id) == "organization_already_trialed"

    async def test_a_lapsed_trial_does_not_free_up_another(self, db, org, plan):
        """The case the user actually hits: trial ran out, try to start again."""
        owner = await db.get(User, org.owner_id)
        subscription = await make_trial(db, org, plan, started_days_ago=30)
        await _grant(db, org, owner)

        subscription.status = STATUS_EXPIRED
        subscription.expired_at = datetime.utcnow()
        await db.commit()

        # Nothing is live, so the "already subscribed" check would let this
        # through — the grant ledger is what stops it.
        assert await EntitlementService.live_subscription(db, org.id) is None
        assert await _trial_already_used(db, owner, org.id) is not None

    async def test_a_second_admin_cannot_restart_the_workspace_trial(self, db, org):
        """Invite a colleague, get another week — the loophole this closes.

        The newcomer has no grant of their own, so a per-user check alone says
        yes. The trial belongs to the organization.
        """
        owner = await db.get(User, org.owner_id)
        await _grant(db, org, owner)

        colleague = await _make_user(db, f"second-{uuid.uuid4().hex[:6]}@acme.test")
        db.add(
            OrganizationMember(
                organization_id=org.id, user_id=colleague.id, role="admin"
            )
        )
        await db.commit()

        assert (
            await _trial_already_used(db, colleague, org.id)
            == "organization_already_trialed"
        )

    async def test_a_new_workspace_does_not_reset_the_users_trial(self, db, org):
        """Delete the workspace, make another — the other obvious dodge."""
        owner = await db.get(User, org.owner_id)
        await _grant(db, org, owner)

        fresh = await _make_org(db, owner)

        assert await _trial_already_used(db, owner, fresh.id) == "user_already_trialed"

    async def test_a_trial_subscription_counts_even_without_a_grant_row(
        self, db, org, plan
    ):
        """Rows predating the grant ledger must not hand out a second trial."""
        owner = await db.get(User, org.owner_id)
        subscription = await make_trial(db, org, plan, started_days_ago=30)
        subscription.status = STATUS_EXPIRED
        await db.commit()

        assert (
            await _trial_already_used(db, owner, org.id)
            == "organization_has_prior_trial_subscription"
        )

    async def test_a_shared_consumer_domain_never_blocks_a_stranger(self, db, org):
        """Two unrelated gmail signups are not the same company."""
        first = await _make_user(db, f"a-{uuid.uuid4().hex[:6]}@gmail.com")
        first_org = await _make_org(db, first)
        await _grant(db, first_org, first)

        second = await _make_user(db, f"b-{uuid.uuid4().hex[:6]}@gmail.com")
        second_org = await _make_org(db, second)

        assert await _trial_already_used(db, second, second_org.id) is None

    async def test_a_corporate_domain_collision_is_allowed_but_recorded(self, db):
        """Second team at a real company: logged, not refused. See the flag."""
        import app.api.v1.endpoints.billing as billing_module

        assert billing_module.BLOCK_REPEAT_TRIALS_BY_DOMAIN is False

        first = await _make_user(db, f"a-{uuid.uuid4().hex[:6]}@bigco.test")
        first_org = await _make_org(db, first)
        await _grant(db, first_org, first)

        colleague = await _make_user(db, f"b-{uuid.uuid4().hex[:6]}@bigco.test")
        colleague_org = await _make_org(db, colleague)

        assert await _trial_already_used(db, colleague, colleague_org.id) is None


# ==================== Upgrading mid-trial ====================


class TestEarlyTrialConversion:
    """Paying before the trial runs out.

    The contract: the trial ends *there and then*, and the plan the customer
    just bought takes over completely — its features, its limits, a clean
    allowance. No half state where the row says ``active`` but something,
    somewhere, still reads a trial that has days left on it.
    """

    @staticmethod
    def _convert(subscription, plan, *, now=None, stripe_status=STATUS_ACTIVE):
        """Run the conversion the checkout endpoint runs, without Stripe."""
        now = now or datetime.utcnow()
        return apply_paid_conversion(
            subscription,
            plan,
            stripe_subscription_id=f"sub_{uuid.uuid4().hex[:10]}",
            stripe_customer_id="cus_converted",
            stripe_status=stripe_status,
            billing_period="monthly",
            period_start=now,
            period_end=now + timedelta(days=30),
            now=now,
        )

    async def test_trial_ends_immediately_and_the_paid_plan_takes_over(
        self, db, org, plan
    ):
        subscription = await make_trial(db, org, plan, started_days_ago=3)

        # Mid-trial, the trial's own limits apply — one agent, not the plan's five.
        before = await EntitlementService().resolve(db, org.id, fresh=True)
        assert before.is_trial
        assert before.limit(catalog.LIMIT_AGENTS) == 1

        assert self._convert(subscription, plan) is True
        await db.commit()

        after = await EntitlementService().resolve(db, org.id, fresh=True)

        # The trial is over, by every measure the product asks about.
        assert not after.is_trial
        assert after.status == STATUS_ACTIVE
        assert after.source == SOURCE_STRIPE
        assert after.days_remaining is None
        assert not after.trial_expiring_soon

        # And the purchased plan is fully in force.
        assert after.is_live
        limits = plan.entitlements["limits"]
        assert after.limit(catalog.LIMIT_AGENTS) == limits[catalog.LIMIT_AGENTS]
        assert after.limit(catalog.LIMIT_WORKFLOWS) == limits[catalog.LIMIT_WORKFLOWS]
        assert after.limit(catalog.LIMIT_MINUTES) == limits[catalog.LIMIT_MINUTES]
        assert after.has(catalog.LEAD_SCORING)
        assert after.has(catalog.API_ACCESS)
        assert after.overage_allowed

    async def test_no_future_trial_end_is_left_behind(self, db, org, plan):
        """The row must not still describe a trial with days left on it."""
        subscription = await make_trial(db, org, plan, started_days_ago=3)
        scheduled_end = subscription.trial_end
        assert scheduled_end > datetime.utcnow()  # four days still to run

        now = datetime.utcnow()
        self._convert(subscription, plan, now=now)
        await db.commit()
        await db.refresh(subscription)

        assert subscription.trial_end <= now
        assert subscription.trial_converted_at is not None
        # The forfeited days are recorded rather than silently overwritten.
        assert subscription.stripe_metadata["trial_end_forfeited"] == (
            scheduled_end.isoformat()
        )

    async def test_agent_capacity_the_trial_blocked_is_available_after_paying(
        self, db, org, plan
    ):
        """The concrete thing the customer was upgrading to get."""
        subscription = await make_trial(db, org, plan, started_days_ago=3)
        service = EntitlementService()

        trialing = (await service.resolve(db, org.id, fresh=True)).with_usage(
            {catalog.LIMIT_AGENTS: 2}
        )
        assert not trialing.within(catalog.LIMIT_AGENTS)  # 2 of 1 — blocked

        self._convert(subscription, plan)
        await db.commit()

        paid = (await service.resolve(db, org.id, fresh=True)).with_usage(
            {catalog.LIMIT_AGENTS: 2}
        )
        assert paid.within(catalog.LIMIT_AGENTS)  # 2 of 5 — room for three more

    async def test_paid_allowance_starts_clean(self, db, org, plan):
        subscription = await make_trial(db, org, plan, started_days_ago=3)
        subscription.current_period_minutes = 55
        subscription.current_period_calls = 20
        subscription.current_period_sms = 11
        subscription.current_period_emails = 90
        await db.commit()

        self._convert(subscription, plan)
        await db.commit()

        ent = await EntitlementService().resolve(db, org.id, fresh=True)
        assert ent.used(catalog.LIMIT_MINUTES) == 0
        assert ent.used(catalog.LIMIT_CALLS) == 0
        # Uncapped, so there is no remaining figure to report.
        assert ent.remaining(catalog.LIMIT_MINUTES) is None

    async def test_conversion_is_recorded_and_the_trial_cannot_be_restarted(
        self, db, org, plan
    ):
        subscription = await make_trial(db, org, plan, started_days_ago=3)
        grant = TrialGrant(
            organization_id=org.id,
            user_id=org.owner_id,
            email_domain="acme.test",
            expires_at=subscription.trial_end,
        )
        db.add(grant)
        await db.commit()

        self._convert(subscription, plan)
        grant.converted = True
        await db.commit()

        owner = await db.get(User, org.owner_id)
        assert await _trial_already_used(db, owner, org.id) is not None

    async def test_the_reconciler_leaves_a_converted_trial_alone(self, db, org, plan):
        """A trial swept mid-conversion must not be dragged into grace."""
        subscription = await make_trial(db, org, plan, started_days_ago=3)
        self._convert(subscription, plan)
        await db.commit()

        report = await reconcile_subscriptions(db)
        await db.refresh(subscription)

        assert report.trials_to_grace == 0
        assert subscription.status == STATUS_ACTIVE
        assert (await EntitlementService().resolve(db, org.id, fresh=True)).is_live

    async def test_converting_an_expired_subscription_is_not_a_trial_conversion(
        self, db, org, plan
    ):
        """Same endpoint, but there is no trial to end — reporting must differ."""
        subscription = Subscription(
            organization_id=org.id,
            plan_id=plan.id,
            status=STATUS_EXPIRED,
            source=SOURCE_STRIPE,
            stripe_subscription_id=f"sub_{uuid.uuid4().hex[:10]}",
            stripe_customer_id="cus_x",
            billing_period="monthly",
            current_period_start=datetime.utcnow() - timedelta(days=40),
            current_period_end=datetime.utcnow() - timedelta(days=10),
        )
        db.add(subscription)
        await db.commit()

        assert self._convert(subscription, plan) is False
        await db.commit()

        assert (await EntitlementService().resolve(db, org.id, fresh=True)).is_live
