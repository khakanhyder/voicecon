"""Admin overview for a chosen period (``/admin/overview/period``).

Seeds activity at known moments and checks that each card counts only what
falls inside the window, that "all time" counts everything, and that the
charts group by the admin's local day (or month for long windows).
"""
import os
import uuid
from datetime import date, datetime, timedelta

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool, StaticPool

from app.api.v1.endpoints.admin import overview_period, revenue
from app.database import Base
from app.models.agent import Agent
from app.models.call import Call, PhoneNumber
from app.models.subscription import STATUS_ACTIVE, SOURCE_STRIPE, Invoice, PaymentFailure, Subscription
from app.models.user import Organization, User
from app.models.wallet import TXN_TOPUP, TXN_USAGE, WalletTransaction
from app.services.billing import wallet as wallet_service
from app.services.billing.entitlements import get_entitlement_service
from app.services.billing.seed_plans import seed_default_plans

pytestmark = [pytest.mark.unit, pytest.mark.billing]

NOW = datetime.utcnow().replace(microsecond=0)


@pytest_asyncio.fixture
async def db() -> AsyncSession:
    url = os.environ.get("TEST_DATABASE_URL", "")
    if url.startswith("postgresql"):
        engine = create_async_engine(url, poolclass=NullPool)
    else:
        engine = create_async_engine(
            "sqlite+aiosqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        await seed_default_plans(session)
        yield session
    await engine.dispose()
    get_entitlement_service().invalidate_all()


async def make_org(db, name, created_at):
    user = User(email=f"{name.lower()}-{uuid.uuid4().hex[:6]}@example.com", hashed_password="x",
                is_active=True, created_at=created_at)
    db.add(user)
    await db.flush()
    org = Organization(name=name, slug=f"{name.lower()}-{uuid.uuid4().hex[:6]}", owner_id=user.id,
                       created_at=created_at)
    db.add(org)
    await db.flush()
    return org, user


def call(org, user, at, *, seconds=60, status="completed"):
    return Call(organization_id=org.id, user_id=user.id, direction="inbound", from_number="+15550000001",
                to_number="+15550000002", status=status, duration_seconds=seconds, created_at=at)


@pytest_asyncio.fixture
async def world(db):
    ten_days = NOW - timedelta(days=10)
    forty_days = NOW - timedelta(days=40)

    old, old_owner = await make_org(db, "Old", forty_days)
    new, new_owner = await make_org(db, "New", ten_days)

    db.add(call(old, old_owner, forty_days, seconds=600))
    db.add(call(new, new_owner, ten_days, seconds=120))
    db.add(call(new, new_owner, ten_days, seconds=0, status="failed"))
    db.add(Agent(organization_id=new.id, user_id=new_owner.id, name="Ava", created_at=ten_days))
    db.add(Agent(organization_id=old.id, user_id=old_owner.id, name="Old agent", created_at=forty_days))
    db.add(PhoneNumber(organization_id=new.id, user_id=new_owner.id, phone_number="+15551112222",
                       created_at=ten_days))

    sub = Subscription(organization_id=new.id, plan_id=(await revenue.plans_by_id(db)).popitem()[0],
                       status=STATUS_ACTIVE, source=SOURCE_STRIPE, current_period_start=ten_days,
                       current_period_end=ten_days + timedelta(days=30))
    db.add(sub)
    await db.flush()
    inv = Invoice(subscription_id=sub.id, organization_id=new.id, provider="stripe", stripe_invoice_id="in_1",
                  status="paid", amount_due=49, amount_paid=49, amount_remaining=0, subtotal=49, total=49,
                  currency="usd", period_start=ten_days, period_end=ten_days + timedelta(days=30), paid_at=ten_days)
    db.add(inv)
    await db.flush()
    db.add(PaymentFailure(invoice_id=inv.id, organization_id=new.id, failure_message="declined",
                          created_at=ten_days))
    await db.commit()

    # PAYG: $20 in 10 days ago, $2 of calls; and a $5 top-up 40 days ago.
    for org, cents, kind, at in ((new, 2000, TXN_TOPUP, ten_days), (new, -200, TXN_USAGE, ten_days),
                                 (old, 500, TXN_TOPUP, forty_days)):
        await wallet_service.apply(db, org.id, amount_cents=cents, type=kind,
                                   idempotency_key=f"t:{uuid.uuid4().hex}", reference_type="stripe_payment_intent")
        await db.commit()
        await db.execute(update(WalletTransaction).where(WalletTransaction.idempotency_key.like("t:%"),
                                                         WalletTransaction.created_at > NOW - timedelta(minutes=5))
                         .values(created_at=at))
        await db.commit()
    return {"old": old, "new": new, "new_owner": new_owner}


async def period(db, start=None, end=None, tz="UTC"):
    return await overview_period.overview_period(start=start, end=end, tz=tz, db=db, _admin=None)


def iso(dt):
    return dt.isoformat() + "Z"


class TestPeriodCounts:
    async def test_last_30_days_counts_only_what_is_inside(self, db, world):
        r = await period(db, start=iso(NOW - timedelta(days=30)))
        assert r["kpis"] == {
            "new_organizations": 1, "new_users": 1, "calls": 2, "minutes": 2.0, "failed_calls": 1,
            "agents_created": 1, "numbers_added": 1, "payment_failures": 1,
        }
        (usd,) = r["revenue"]["currencies"]
        assert usd["subscriptions"] == 49
        assert usd["topups"] == 20
        assert usd["cash_collected"] == 69
        assert usd["payg_spent"] == 2
        assert usd["unused_credit"] == 23  # balances are "now": 18 + 5
        assert r["revenue"]["paying_workspaces"] == 1

    async def test_all_time_counts_everything(self, db, world):
        r = await period(db)
        assert r["start"] is None
        assert r["kpis"]["new_organizations"] == 2
        assert r["kpis"]["calls"] == 3
        assert r["kpis"]["minutes"] == 12.0
        assert r["kpis"]["agents_created"] == 2
        assert r["revenue"]["currencies"][0]["cash_collected"] == 74

    async def test_closed_window_in_the_past(self, db, world):
        r = await period(db, start=iso(NOW - timedelta(days=45)), end=iso(NOW - timedelta(days=20)))
        assert r["kpis"]["new_organizations"] == 1
        assert r["kpis"]["calls"] == 1
        assert r["revenue"]["currencies"][0]["topups"] == 5

    async def test_end_is_exclusive(self, db, world):
        moment = NOW - timedelta(days=10)
        before = await period(db, start=iso(moment - timedelta(days=1)), end=iso(moment))
        assert before["kpis"]["calls"] == 0
        including = await period(db, start=iso(moment - timedelta(days=1)), end=iso(moment + timedelta(seconds=1)))
        assert including["kpis"]["calls"] == 2

    async def test_empty_platform(self, db):
        r = await period(db)
        assert r["kpis"]["calls"] == 0
        assert r["calls_series"] and r["signups_series"]


class TestCharts:
    async def test_daily_series_is_zero_filled(self, db, world):
        r = await period(db, start=iso(NOW - timedelta(days=30)))
        assert r["granularity"] == "day"
        assert len(r["calls_series"]) in (30, 31)
        assert sum(p["calls"] for p in r["calls_series"]) == 2
        day = (NOW - timedelta(days=10)).date().isoformat()
        assert next(p for p in r["calls_series"] if p["date"] == day)["minutes"] == 2.0
        assert sum(p["users"] for p in r["signups_series"]) == 1

    async def test_long_window_is_monthly(self, db, world):
        r = await period(db, start=iso(NOW - timedelta(days=200)))
        assert r["granularity"] == "month"
        assert all(p["date"].endswith("-01") for p in r["calls_series"])
        assert sum(p["calls"] for p in r["calls_series"]) == 3

    async def test_buckets_follow_the_admins_time_zone(self, db, world):
        # 20:00 UTC is 01:00 the next day in Karachi (UTC+5).
        evening = (NOW - timedelta(days=3)).replace(hour=20, minute=0, second=0)
        db.add(call(world["new"], world["new_owner"], evening))
        await db.commit()
        window = dict(start=iso(NOW - timedelta(days=5)))
        utc = await period(db, **window, tz="UTC")
        karachi = await period(db, **window, tz="Asia/Karachi")
        utc_day = evening.date().isoformat()
        next_day = (evening.date() + timedelta(days=1)).isoformat()
        assert next(p for p in utc["calls_series"] if p["date"] == utc_day)["calls"] == 1
        assert next(p for p in karachi["calls_series"] if p["date"] == next_day)["calls"] == 1
        assert karachi["tz"] == "Asia/Karachi"

    def test_month_buckets_cross_the_year(self):
        months = overview_period._buckets(date(2025, 11, 15), date(2026, 2, 3), monthly=True)
        assert [m.isoformat() for m in months] == ["2025-11-01", "2025-12-01", "2026-01-01", "2026-02-01"]


class TestValidation:
    async def test_bad_input_is_a_422(self, db):
        for kwargs in ({"start": "yesterday"}, {"tz": "Mars/Base"},
                       {"start": iso(NOW), "end": iso(NOW - timedelta(days=1))}):
            with pytest.raises(HTTPException) as err:
                await period(db, **kwargs)
            assert err.value.status_code == 422

    async def test_end_in_the_future_is_capped_at_now(self, db, world):
        r = await period(db, start=iso(NOW - timedelta(days=30)), end=iso(NOW + timedelta(days=30)))
        assert r["kpis"]["calls"] == 2
        assert r["calls_series"][-1]["date"] <= (datetime.utcnow() + timedelta(days=1)).date().isoformat()
