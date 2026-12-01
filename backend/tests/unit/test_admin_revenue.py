"""Admin revenue tracking: the Payments list, the revenue summary, PAYG wallets.

All three endpoints only read. These tests seed one of each kind of money
movement and check that each lands in the right bucket:

- a paid subscription invoice and a top-up are cash collected;
- a top-up refund is money out; a refunded invoice is listed but not counted;
- a manual admin adjustment is listed but is never cash;
- usage is PAYG spend, not revenue; the remaining balance is unused credit.
"""
import os
import uuid
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool, StaticPool

from app.api.v1.endpoints.admin import revenue
from app.api.v1.endpoints.admin._common import PageParams
from app.database import Base
from app.models.subscription import SOURCE_STRIPE, STATUS_ACTIVE, Invoice, Subscription, SubscriptionPlan
from app.models.user import Organization, User
from app.models.wallet import TXN_ADJUSTMENT, TXN_REFUND, TXN_TOPUP, TXN_USAGE
from app.services.billing import prepaid
from app.services.billing import wallet as wallet_service
from app.services.billing.entitlements import get_entitlement_service
from app.services.billing.seed_plans import seed_default_plans
from sqlalchemy import select

pytestmark = [pytest.mark.unit, pytest.mark.billing]


@pytest_asyncio.fixture
async def db() -> AsyncSession:
    # SQLite by default; set TEST_DATABASE_URL to a throwaway Postgres
    # database to check the UNION query on the production engine too.
    url = os.environ.get("TEST_DATABASE_URL", "")
    if url.startswith("postgresql"):
        engine = create_async_engine(url, poolclass=NullPool)
    else:
        engine = create_async_engine(
            "sqlite+aiosqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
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


async def make_org(db, name):
    user = User(email=f"{name.lower()}-{uuid.uuid4().hex[:6]}@example.com", hashed_password="x", is_active=True)
    db.add(user)
    await db.flush()
    org = Organization(name=name, slug=f"{name.lower()}-{uuid.uuid4().hex[:6]}", owner_id=user.id)
    db.add(org)
    await db.commit()
    return org, user


async def move(db, org, cents, txn_type, ref_type=None, ref_id=None, actor="system"):
    await wallet_service.apply(
        db, org.id, amount_cents=cents, type=txn_type, idempotency_key=f"t:{uuid.uuid4().hex}",
        reference_type=ref_type, reference_id=ref_id, actor_type=actor,
    )


def invoice(sub, *, provider, amount, status, ref):
    now = datetime.utcnow()
    return Invoice(
        subscription_id=sub.id, organization_id=sub.organization_id, provider=provider,
        stripe_invoice_id=ref if provider == "stripe" else None,
        polar_order_id=ref if provider == "polar" else None,
        status=status, amount_due=amount, amount_paid=amount, amount_remaining=0,
        subtotal=amount, total=amount, currency="usd",
        period_start=now, period_end=now + timedelta(days=30), paid_at=now,
    )


@pytest_asyncio.fixture
async def world(db):
    # Payer: PAYG, topped up $50 by Stripe, spent $3, $2 refunded.
    payer, payer_owner = await make_org(db, "Payer")
    await prepaid.activate(db, payer.id)
    await move(db, payer, 5000, TXN_TOPUP, "stripe_payment_intent", "pi_1", "stripe")
    await move(db, payer, -300, TXN_USAGE, "call", "c1")
    await move(db, payer, -200, TXN_REFUND, "stripe_charge", "ch_1", "stripe")
    await db.commit()

    # Subscriber: Stripe Growth, one paid invoice and one refunded Polar order.
    subscriber, _ = await make_org(db, "Subscriber")
    growth = (await db.execute(select(SubscriptionPlan).where(SubscriptionPlan.slug == "growth"))).scalar_one()
    now = datetime.utcnow()
    sub = Subscription(
        organization_id=subscriber.id, plan_id=growth.id, status=STATUS_ACTIVE, source=SOURCE_STRIPE,
        current_period_start=now, current_period_end=now + timedelta(days=30),
    )
    db.add(sub)
    await db.flush()
    db.add(invoice(sub, provider="stripe", amount=Decimal("49.00"), status="paid", ref="in_1"))
    db.add(invoice(sub, provider="polar", amount=Decimal("29.00"), status="refunded", ref="ord_1"))
    await db.commit()

    # Never paid: on PAYG, nothing in.
    never, _ = await make_org(db, "Never")
    await prepaid.activate(db, never.id)
    await db.commit()

    # Comped: on PAYG, only staff credit — still "never paid".
    comped, _ = await make_org(db, "Comped")
    await prepaid.activate(db, comped.id)
    await move(db, comped, 500, TXN_ADJUSTMENT, actor="admin")
    await db.commit()

    # Empty: paid $10, spent it all.
    empty, _ = await make_org(db, "Empty")
    await prepaid.activate(db, empty.id)
    await move(db, empty, 1000, TXN_TOPUP, "polar_order", "ord_2", "polar")
    await move(db, empty, -1000, TXN_USAGE, "call", "c2")
    await db.commit()

    return {"payer": payer, "payer_owner": payer_owner, "subscriber": subscriber,
            "never": never, "comped": comped, "empty": empty}


async def payments(db, **kw):
    args = dict(kind=None, provider=None, q=None, date_from=None, date_to=None, organization_id=None)
    args.update(kw)
    return await revenue.list_payments(**args, params=PageParams(page=1, page_size=50), db=db, _admin=None)


class TestPayments:
    async def test_lists_every_payment_with_cash_totals(self, db, world):
        result = await payments(db)
        kinds = sorted(i["kind"] for i in result["items"])
        assert kinds == ["adjustment", "refund", "subscription", "subscription", "topup", "topup"]
        (usd,) = result["totals"]
        assert usd["collected"] == 49 + 50 + 10
        assert usd["refunded"] == 2
        assert usd["net"] == 107
        assert usd["adjustments"] == 5  # staff credit is never cash
        assert usd["payments"] == 3

    async def test_refunded_invoice_is_listed_but_not_counted(self, db, world):
        result = await payments(db, provider="polar")
        refunded = next(i for i in result["items"] if i["kind"] == "subscription")
        assert refunded["status"] == "refunded" and refunded["counted"] is False
        assert result["totals"][0]["collected"] == 10  # only the Polar top-up

    async def test_filters(self, db, world):
        topups = await payments(db, kind="topup")
        assert {i["organization_name"] for i in topups["items"]} == {"Payer", "Empty"}
        by_owner = await payments(db, q=world["payer_owner"].email)
        assert {i["organization_name"] for i in by_owner["items"]} == {"Payer"}
        assert by_owner["items"][0]["owner_email"] == world["payer_owner"].email
        tomorrow = (datetime.utcnow() + timedelta(days=1)).date().isoformat()
        assert (await payments(db, date_from=tomorrow))["total"] == 0
        assert (await payments(db, date_to=tomorrow))["total"] == 6

    async def test_providers(self, db, world):
        rows = (await payments(db))["items"]
        by = {(i["organization_name"], i["kind"]): i["provider"] for i in rows if i["kind"] != "subscription"}
        assert by[("Payer", "topup")] == "stripe"
        assert by[("Payer", "refund")] == "stripe"
        assert by[("Empty", "topup")] == "polar"
        assert by[("Comped", "adjustment")] == "admin"


class TestSummary:
    async def test_keeps_cash_spend_and_credit_apart(self, db, world):
        result = await revenue.revenue_summary(days=30, db=db, _admin=None)
        (usd,) = result["currencies"]
        assert usd["subscriptions"] == 49
        assert usd["topups"] == 60
        assert usd["refunds"] == 2
        assert usd["cash_collected"] == 107
        assert usd["payg_spent"] == 13
        # Payer 45 + Comped 5 + Empty 0 left to spend.
        assert usd["unused_credit"] == 50
        assert result["paying_workspaces"] == 3
        assert result["topup_workspaces"] == 2

    async def test_empty_platform(self, db):
        result = await revenue.revenue_summary(days=30, db=db, _admin=None)
        assert result["currencies"][0]["cash_collected"] == 0
        assert result["paying_workspaces"] == 0


async def wallets(db, **kw):
    args = dict(status_filter=None, q=None)
    args.update(kw)
    return await revenue.list_wallets(**args, params=PageParams(page=1, page_size=50), db=db, _admin=None)


class TestWallets:
    async def test_status_per_workspace(self, db, world):
        result = await wallets(db)
        status = {r["organization_name"]: r["status"] for r in result["items"]}
        assert status == {"Payer": "active", "Never": "never_paid", "Comped": "never_paid", "Empty": "empty"}
        assert "Subscriber" not in status  # not on PAYG, no wallet
        assert result["counts"] == {"never_paid": 2, "empty": 1, "low": 0, "dormant": 0, "active": 1}
        payer = next(r for r in result["items"] if r["organization_name"] == "Payer")
        assert payer["balance"] == 45
        assert payer["total_topped_up"] == 50
        assert payer["total_refunded"] == 2
        assert payer["spent_30d"] == 3
        assert payer["on_payg"] is True
        # Latest top-up first, never-paid after.
        assert [r["organization_name"] for r in result["items"]][:2] == ["Empty", "Payer"]

    async def test_low(self, db, world):
        payer = world["payer"]
        await move(db, payer, -4200, TXN_USAGE, "call", "c3")  # $3 left, under the $5 line
        await db.commit()
        assert {r["organization_name"]: r["status"] for r in (await wallets(db))["items"]}["Payer"] == "low"

    async def test_dormant_after_30_quiet_days(self, db, world):
        from sqlalchemy import update
        from app.models.wallet import WalletTransaction

        old = datetime.utcnow() - timedelta(days=31)
        await db.execute(
            update(WalletTransaction)
            .where(WalletTransaction.organization_id == world["payer"].id)
            .values(created_at=old)
        )
        await db.commit()
        status = {r["organization_name"]: r["status"] for r in (await wallets(db))["items"]}
        assert status["Payer"] == "dormant"

    async def test_fresh_topup_is_active_not_dormant(self, db, world):
        await move(db, world["never"], 2000, TXN_TOPUP, "stripe_payment_intent", "pi_new", "stripe")
        await db.commit()
        status = {r["organization_name"]: r["status"] for r in (await wallets(db))["items"]}
        assert status["Never"] == "active"

    async def test_filter_and_search(self, db, world):
        never = await wallets(db, status_filter="never_paid")
        assert {r["organization_name"] for r in never["items"]} == {"Never", "Comped"}
        assert never["counts"]["active"] == 1  # counts stay platform-wide
        found = await wallets(db, q="empt")
        assert [r["organization_name"] for r in found["items"]] == ["Empty"]
