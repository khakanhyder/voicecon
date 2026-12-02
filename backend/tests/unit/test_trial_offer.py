"""Which plan a free trial runs on, and the admin switch that decides it.

"Free trial allowed" on a plan is the only thing that offers a trial. With no
plan ticked there is no trial: the old fallback to the highest tier handed out
Agency trials while the admin page said "No plan currently offers a free trial".
"""
import uuid

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.v1.endpoints import billing as billing_endpoints
from app.api.v1.endpoints.admin import billing as admin_billing
from app.database import Base
from app.models.subscription import STATUS_TRIALING, SubscriptionPlan
from app.models.user import Organization, User
from app.services.billing import catalog
from app.services.billing import trial as trial_service
from app.services.billing.entitlements import get_entitlement_service
from app.services.billing.seed_plans import seed_default_plans

pytestmark = [pytest.mark.unit, pytest.mark.billing]


@pytest_asyncio.fixture
async def db() -> AsyncSession:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        await seed_default_plans(session)
        await session.commit()
        yield session
    await engine.dispose()
    get_entitlement_service().invalidate_all()


async def plans(db) -> dict[str, SubscriptionPlan]:
    rows = (await db.execute(select(SubscriptionPlan))).scalars().all()
    return {p.slug: p for p in rows}


async def no_trials(db) -> None:
    await db.execute(update(SubscriptionPlan).values(is_trialable=False))
    await db.commit()


async def new_org(db) -> tuple[Organization, User]:
    user = User(email=f"t-{uuid.uuid4().hex[:6]}@example.com", hashed_password="x", is_active=True)
    db.add(user)
    await db.flush()
    org = Organization(name="Acme", slug=f"acme-{uuid.uuid4().hex[:6]}", owner_id=user.id)
    db.add(org)
    await db.commit()
    return org, user


async def set_trial(db, **body):
    return await admin_billing.set_trial_length(
        admin_billing.TrialLength(**body), request=None, db=db, admin=None
    )


class TestTrialPlan:
    async def test_seeded_catalogue_trials_growth(self, db):
        plan = await trial_service.get_trial_plan(db, None)
        assert plan is not None and plan.slug == catalog.TRIAL_PLAN_SLUG

    async def test_no_plan_ticked_means_no_trial(self, db):
        await no_trials(db)
        assert await trial_service.get_trial_plan(db, None) is None

        org, user = await new_org(db)
        with pytest.raises(trial_service.TrialUnavailable) as exc:
            await trial_service.grant_trial(db, organization_id=org.id, user=user)
        assert exc.value.reason == "no_plan_available"

    async def test_requested_plan_without_trial_gets_the_trial_plan(self, db):
        by_slug = await plans(db)
        plan = await trial_service.get_trial_plan(db, by_slug["agency"].id)
        assert plan.slug == catalog.TRIAL_PLAN_SLUG

    async def test_pay_as_you_go_is_never_a_trial_plan(self, db):
        await no_trials(db)
        await db.execute(
            update(SubscriptionPlan)
            .where(SubscriptionPlan.slug == catalog.PREPAID_PLAN_SLUG)
            .values(is_trialable=True)
        )
        await db.commit()
        assert await trial_service.get_trial_plan(db, None) is None

    async def test_trial_runs_on_the_plan_with_its_length(self, db):
        by_slug = await plans(db)
        await set_trial(db, days=10, plan_id=str(by_slug["scale"].id))
        org, user = await new_org(db)
        sub = await trial_service.grant_trial(db, organization_id=org.id, user=user)
        assert sub.status == STATUS_TRIALING
        assert sub.plan_id == by_slug["scale"].id
        assert (sub.trial_end - sub.trial_start).days == 10


class TestTrialOffer:
    async def test_describes_the_trial(self, db):
        offer = await billing_endpoints.get_trial_offer(db=db)
        assert offer.available is True
        assert offer.plan_name == "Growth"
        assert offer.days == catalog.DEFAULT_TRIAL_DAYS

    async def test_off_keeps_the_saved_length(self, db):
        await set_trial(db, days=9, plan_id=None)
        offer = await billing_endpoints.get_trial_offer(db=db)
        assert offer.available is False
        assert offer.plan_id is None
        assert offer.days == 9


class TestAdminTrialSetting:
    async def test_choosing_a_plan_leaves_only_that_plan_trialable(self, db):
        by_slug = await plans(db)
        result = await set_trial(db, days=7, plan_id=str(by_slug["starter"].id))
        assert result["enabled"] is True and result["plan_name"] == "Starter"
        after = await plans(db)
        assert [s for s, p in after.items() if p.is_trialable] == ["starter"]
        assert {p.trial_days for p in after.values()} == {7}

    async def test_null_switches_trials_off(self, db):
        result = await set_trial(db, days=7, plan_id=None)
        assert result["enabled"] is False
        assert not any(p.is_trialable for p in (await plans(db)).values())

    async def test_days_only_keeps_the_trial_plan(self, db):
        await set_trial(db, days=21)
        after = await plans(db)
        assert [s for s, p in after.items() if p.is_trialable] == [catalog.TRIAL_PLAN_SLUG]
        assert {p.trial_days for p in after.values()} == {21}

    async def test_refuses_pay_as_you_go(self, db):
        by_slug = await plans(db)
        with pytest.raises(HTTPException) as exc:
            await set_trial(db, days=7, plan_id=str(by_slug[catalog.PREPAID_PLAN_SLUG].id))
        assert exc.value.status_code == 400
        # Nothing changed.
        assert (await plans(db))[catalog.TRIAL_PLAN_SLUG].is_trialable


class TestGraceKeepsTrialLimits:
    """The few days after a trial keep the agents running, nothing more: no
    card is on file, so the trial plan's full allowance must stay locked."""

    async def _agency_trial(self, db):
        by_slug = await plans(db)
        await set_trial(db, days=14, plan_id=str(by_slug["agency"].id))
        org, user = await new_org(db)
        sub = await trial_service.grant_trial(db, organization_id=org.id, user=user)
        await db.commit()
        return org, sub

    @staticmethod
    def assert_trial_limits(ent):
        assert catalog.PHONE_NUMBER_PURCHASE not in ent.features
        for key, value in catalog.TRIAL_ENTITLEMENTS["limits"].items():
            assert ent.limits[key] == value, key

    async def test_during_trial(self, db):
        org, _ = await self._agency_trial(db)
        ent = await get_entitlement_service().resolve(db, org.id, fresh=True)
        assert ent.status == STATUS_TRIALING
        self.assert_trial_limits(ent)

    async def test_lapsed_trial_before_the_reconciler_runs(self, db):
        from datetime import datetime, timedelta

        org, sub = await self._agency_trial(db)
        sub.trial_end = datetime.utcnow() - timedelta(hours=1)
        await db.commit()
        ent = await get_entitlement_service().resolve(db, org.id, fresh=True)
        assert ent.status == "grace"
        self.assert_trial_limits(ent)

    async def test_grace_set_by_the_reconciler(self, db):
        from datetime import datetime, timedelta

        from app.services.billing.reconciler import reconcile_subscriptions

        org, sub = await self._agency_trial(db)
        sub.trial_end = datetime.utcnow() - timedelta(hours=1)
        await db.commit()
        await reconcile_subscriptions(db)
        await db.refresh(sub)
        assert sub.status == "grace"
        ent = await get_entitlement_service().resolve(db, org.id, fresh=True)
        assert ent.status == "grace"
        self.assert_trial_limits(ent)
