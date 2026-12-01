"""Revenue tracking for platform admins: who paid, how much, and who has not.

Read-only. Nothing here moves money or changes a balance; it reads the two
places payments are already recorded:

* ``invoices`` — Stripe invoices and Polar orders for subscriptions. Overage is
  billed on the subscription's own invoice (see ``overage_billing``), so it is
  already inside these amounts and is never counted a second time.
* ``wallet_transactions`` — Pay As You Go. ``topup`` is money the customer
  paid in, ``refund`` is money given back (or restored after a won dispute),
  ``adjustment`` is credit staff added or removed by hand (not cash).

Four numbers are kept apart on purpose:

* **Cash collected** — paid subscription invoices + top-ups + refunds.
* **MRR** — subscriptions only; stays on the overview endpoint, unchanged.
* **PAYG spent** — credit customers used on calls and number rent.
* **Unused credit** — prepaid balances not yet spent (owed to customers).
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import BigInteger, String, case, cast, func, literal, null, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin import require_platform_admin
from app.database import get_db
from app.models.subscription import Invoice, SubscriptionPlan
from app.models.user import Organization, User
from app.models.wallet import (
    TXN_ADJUSTMENT,
    TXN_NUMBER_FEE,
    TXN_REFUND,
    TXN_TOPUP,
    TXN_USAGE,
    Wallet,
    WalletTransaction,
)
from app.services.billing import catalog

from ._common import PageParams, iso, latest_subscriptions, like, paginated, plans_by_id, subscription_view, utcnow

router = APIRouter()

KIND_SUBSCRIPTION = "subscription"
PAYMENT_KINDS = (KIND_SUBSCRIPTION, TXN_TOPUP, TXN_REFUND, TXN_ADJUSTMENT)
PROVIDERS = ("stripe", "polar", "admin")

#: Wallet statuses, in the order a row is tested (first match wins).
WALLET_NEVER_PAID = "never_paid"
WALLET_EMPTY = "empty"
WALLET_LOW = "low"
WALLET_DORMANT = "dormant"
WALLET_ACTIVE = "active"
WALLET_STATUSES = (WALLET_NEVER_PAID, WALLET_EMPTY, WALLET_LOW, WALLET_DORMANT, WALLET_ACTIVE)

#: No top-up and no spend for this long makes a funded wallet "dormant".
DORMANT_AFTER = timedelta(days=30)


def _money(cents: int) -> float:
    return float(Decimal(int(cents or 0)) / 100)


def _parse_day(raw: Optional[str], what: str) -> Optional[datetime]:
    if not raw:
        return None
    try:
        return datetime.combine(date.fromisoformat(raw), datetime.min.time())
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{what} must be a date like 2026-12-01.")


# ---------------------------------------------------------------------------
# Every payment, from both tables, as one list
# ---------------------------------------------------------------------------


def _payments_union():
    """Subscription invoices and wallet money movements in one shape.

    ``counted`` is 1 when the row is real cash (in or out) and belongs in the
    totals: a paid invoice, a top-up, a refund. A refunded invoice and a manual
    adjustment are listed but not counted.
    """
    invoices = select(
        cast(Invoice.id, String).label("id"),
        Invoice.organization_id.label("organization_id"),
        literal(KIND_SUBSCRIPTION, String).label("kind"),
        cast(Invoice.provider, String).label("provider"),
        cast(func.round(Invoice.amount_paid * 100), BigInteger).label("amount_cents"),
        func.lower(func.coalesce(Invoice.currency, "usd")).label("currency"),
        cast(Invoice.status, String).label("status"),
        cast(func.coalesce(Invoice.stripe_invoice_id, Invoice.polar_order_id), String).label("reference"),
        cast(Invoice.invoice_number, String).label("description"),
        cast(Invoice.hosted_invoice_url, String).label("link"),
        func.coalesce(Invoice.paid_at, Invoice.created_at).label("at"),
        case((Invoice.status == "paid", 1), else_=0).label("counted"),
    ).where(Invoice.amount_paid > 0)

    wallet = select(
        cast(WalletTransaction.id, String).label("id"),
        WalletTransaction.organization_id.label("organization_id"),
        cast(WalletTransaction.type, String).label("kind"),
        case(
            (WalletTransaction.type == TXN_ADJUSTMENT, "admin"),
            (WalletTransaction.reference_type.like("stripe%"), "stripe"),
            (WalletTransaction.reference_type.like("polar%"), "polar"),
            else_=WalletTransaction.actor_type,
        ).label("provider"),
        cast(WalletTransaction.amount_cents, BigInteger).label("amount_cents"),
        func.lower(WalletTransaction.currency).label("currency"),
        literal("completed", String).label("status"),
        cast(WalletTransaction.reference_id, String).label("reference"),
        cast(WalletTransaction.description, String).label("description"),
        cast(null(), String).label("link"),
        WalletTransaction.created_at.label("at"),
        case((WalletTransaction.type == TXN_ADJUSTMENT, 0), else_=1).label("counted"),
    ).where(WalletTransaction.type.in_((TXN_TOPUP, TXN_REFUND, TXN_ADJUSTMENT)))

    return union_all(invoices, wallet).subquery("payments")


@router.get("/billing/payments")
async def list_payments(
    kind: Optional[str] = Query(None, pattern="^(subscription|topup|refund|adjustment)$"),
    provider: Optional[str] = Query(None, pattern="^(stripe|polar|admin)$"),
    q: Optional[str] = Query(None, max_length=200),
    date_from: Optional[str] = Query(None, max_length=10),
    date_to: Optional[str] = Query(None, max_length=10),
    organization_id: Optional[str] = None,
    params: PageParams = Depends(),
    db: AsyncSession = Depends(get_db),
    _admin=Depends(require_platform_admin),
):
    """Every payment across the platform, newest first, with totals for the filter."""
    p = _payments_union()
    start = _parse_day(date_from, "From")
    end = _parse_day(date_to, "To")

    filters = []
    if kind:
        filters.append(p.c.kind == kind)
    if provider:
        filters.append(p.c.provider == provider)
    if start:
        filters.append(p.c.at >= start)
    if end:
        filters.append(p.c.at < end + timedelta(days=1))
    if organization_id:
        try:
            filters.append(p.c.organization_id == uuid.UUID(organization_id))
        except ValueError:
            raise HTTPException(status_code=422, detail="Unknown organization")
    if q and q.strip():
        term = like(q.strip())
        filters.append(or_(Organization.name.ilike(term), User.email.ilike(term), p.c.reference.ilike(term)))

    base = (
        select(p, Organization.name.label("organization_name"), User.email.label("owner_email"))
        .join(Organization, Organization.id == p.c.organization_id)
        .outerjoin(User, User.id == Organization.owner_id)
        .where(*filters)
    )
    filtered = base.subquery("filtered")

    total = int((await db.execute(select(func.count()).select_from(filtered))).scalar() or 0)
    rows = (
        await db.execute(
            select(filtered)
            .order_by(filtered.c.at.desc(), filtered.c.id.desc())
            .offset(params.offset)
            .limit(params.page_size)
        )
    ).all()

    sums = (
        await db.execute(
            select(
                filtered.c.currency,
                filtered.c.kind,
                filtered.c.counted,
                func.coalesce(func.sum(filtered.c.amount_cents), 0),
                func.count(),
            ).group_by(filtered.c.currency, filtered.c.kind, filtered.c.counted)
        )
    ).all()

    totals: Dict[str, Dict[str, int]] = defaultdict(
        lambda: {"collected": 0, "refunded": 0, "adjustments": 0, "payments": 0}
    )
    for currency, row_kind, counted, cents, count in sums:
        t = totals[currency or "usd"]
        cents = int(cents or 0)
        if row_kind == TXN_ADJUSTMENT:
            t["adjustments"] += cents
        elif not counted:
            continue  # a refunded invoice: listed, not cash
        elif row_kind == TXN_REFUND:
            t["refunded"] -= cents  # refunds are stored negative
        else:
            t["collected"] += cents
            t["payments"] += int(count or 0)

    items = [
        {
            "id": r.id,
            "organization_id": str(r.organization_id),
            "organization_name": r.organization_name,
            "owner_email": r.owner_email,
            "kind": r.kind,
            "provider": r.provider,
            "amount": _money(r.amount_cents),
            "currency": r.currency or "usd",
            "status": r.status,
            "counted": bool(r.counted),
            "reference": r.reference,
            "description": r.description,
            "link": r.link,
            "at": iso(r.at),
        }
        for r in rows
    ]
    result = paginated(items, total, params)
    result["totals"] = [
        {
            "currency": currency,
            "collected": _money(t["collected"]),
            "refunded": _money(t["refunded"]),
            "net": _money(t["collected"] - t["refunded"]),
            "payments": t["payments"],
            "adjustments": _money(t["adjustments"]),
        }
        for currency, t in sorted(totals.items())
    ]
    return result


# ---------------------------------------------------------------------------
# Headline numbers for the overview
# ---------------------------------------------------------------------------


@router.get("/billing/revenue-summary")
async def revenue_summary(
    days: int = Query(30, ge=1, le=366),
    db: AsyncSession = Depends(get_db),
    _admin=Depends(require_platform_admin),
):
    """Cash collected, PAYG spend and unused credit, per currency."""
    result = await revenue_between(db, since=utcnow() - timedelta(days=days), until=None)
    return {"days": days, **result}


# ---------------------------------------------------------------------------
# Every Pay As You Go workspace, and where its wallet stands
# ---------------------------------------------------------------------------


@router.get("/billing/wallets")
async def list_wallets(
    status_filter: Optional[str] = Query(
        None, alias="status", pattern="^(never_paid|empty|low|dormant|active)$"
    ),
    q: Optional[str] = Query(None, max_length=200),
    params: PageParams = Depends(),
    db: AsyncSession = Depends(get_db),
    _admin=Depends(require_platform_admin),
):
    """Workspaces on Pay As You Go, or holding a wallet, with a status each.

    ``never_paid`` has never topped up; ``empty`` is at or below zero (calls
    blocked); ``low`` is under the plan's low-balance line; ``dormant`` has
    credit but no top-up and no spend for 30 days; ``active`` is everything else.
    """
    now = utcnow()
    plans = await plans_by_id(db)
    prepaid_ids = {pid for pid, plan in plans.items() if catalog.is_prepaid(plan.entitlements or {})}
    latest = await latest_subscriptions(db)

    on_payg = {org_id for org_id, sub in latest.items() if sub.plan_id in prepaid_ids}
    wallets = {w.organization_id: w for w in (await db.execute(select(Wallet))).scalars().all()}
    org_ids = on_payg | set(wallets)
    if not org_ids:
        result = paginated([], 0, params)
        result["counts"] = {s: 0 for s in WALLET_STATUSES}
        return result

    orgs = (
        await db.execute(
            select(Organization, User.email)
            .outerjoin(User, User.id == Organization.owner_id)
            .where(Organization.id.in_(org_ids))
        )
    ).all()

    agg = (
        await db.execute(
            select(
                WalletTransaction.organization_id,
                WalletTransaction.type,
                func.coalesce(func.sum(WalletTransaction.amount_cents), 0),
                func.count(),
                func.max(WalletTransaction.created_at),
            )
            .where(WalletTransaction.organization_id.in_(org_ids))
            .group_by(WalletTransaction.organization_id, WalletTransaction.type)
        )
    ).all()
    spent_30d = dict(
        (
            await db.execute(
                select(WalletTransaction.organization_id, func.coalesce(func.sum(WalletTransaction.amount_cents), 0))
                .where(
                    WalletTransaction.organization_id.in_(org_ids),
                    WalletTransaction.type.in_((TXN_USAGE, TXN_NUMBER_FEE)),
                    WalletTransaction.created_at >= now - DORMANT_AFTER,
                )
                .group_by(WalletTransaction.organization_id)
            )
        ).all()
    )
    stats: Dict[uuid.UUID, Dict[str, Any]] = defaultdict(dict)
    for org_id, txn_type, cents, count, last_at in agg:
        stats[org_id][txn_type] = (int(cents or 0), int(count or 0), last_at)

    default_prepaid = next(
        (plans[pid] for pid in sorted(prepaid_ids, key=lambda i: (plans[i].sort_order or 0, str(i)))
         if plans[pid].is_active),
        None,
    ) or (plans[next(iter(prepaid_ids))] if prepaid_ids else None)

    def low_line_cents(plan: Optional[SubscriptionPlan]) -> int:
        doc = plan.entitlements if plan is not None else None
        low = catalog.billing_config(doc or {}).get("low_balance") or 0
        try:
            return int((Decimal(str(low)) * 100).to_integral_value())
        except Exception:  # noqa: BLE001 — a bad stored value must not break the list
            return 0

    term = (q or "").strip().lower()
    rows: List[Dict[str, Any]] = []
    for org, owner_email in orgs:
        if term and term not in (org.name or "").lower() and term not in (owner_email or "").lower():
            continue
        wallet = wallets.get(org.id)
        sub = latest.get(org.id)
        plan = plans.get(sub.plan_id) if sub else None
        s = stats.get(org.id, {})
        topup_cents, topup_count, last_topup = s.get(TXN_TOPUP, (0, 0, None))
        refund_cents = s.get(TXN_REFUND, (0, 0, None))[0]
        usage_last = s.get(TXN_USAGE, (0, 0, None))[2]
        fee_last = s.get(TXN_NUMBER_FEE, (0, 0, None))[2]
        last_spend = max((d for d in (usage_last, fee_last) if d is not None), default=None)
        spent_cents = -int(spent_30d.get(org.id, 0) or 0)
        total_spent = -(s.get(TXN_USAGE, (0, 0, None))[0] + s.get(TXN_NUMBER_FEE, (0, 0, None))[0])
        balance = int(wallet.balance_cents) if wallet else 0
        low_cents = low_line_cents(plan if plan is not None and plan.id in prepaid_ids else default_prepaid)

        if topup_count == 0:
            wallet_status = WALLET_NEVER_PAID
        elif balance <= 0:
            wallet_status = WALLET_EMPTY
        elif low_cents and balance <= low_cents:
            wallet_status = WALLET_LOW
        elif max(d for d in (last_spend, last_topup) if d is not None) < now - DORMANT_AFTER:
            # Neither a top-up nor any spend for 30 days. A fresh top-up is
            # activity: that customer just paid.
            wallet_status = WALLET_DORMANT
        else:
            wallet_status = WALLET_ACTIVE

        view = subscription_view(sub, plans, now) if sub else None
        rows.append(
            {
                "organization_id": str(org.id),
                "organization_name": org.name,
                "organization_active": bool(org.is_active),
                "owner_email": owner_email,
                "on_payg": org.id in on_payg,
                "plan_name": plan.name if plan else None,
                "subscription_status": view["status"] if view else None,
                "status": wallet_status,
                "currency": (wallet.currency if wallet else None) or "usd",
                "balance": _money(balance),
                "total_topped_up": _money(topup_cents),
                "topups": topup_count,
                "total_refunded": _money(-refund_cents),
                "total_spent": _money(total_spent),
                "spent_30d": _money(spent_cents),
                "last_topup_at": iso(last_topup),
                "last_spend_at": iso(last_spend),
                "auto_recharge": bool(wallet and wallet.auto_recharge_enabled),
                "_sort": (last_topup or datetime.min, org.created_at or datetime.min),
            }
        )

    counts = {s: 0 for s in WALLET_STATUSES}
    for r in rows:
        counts[r["status"]] += 1
    if status_filter:
        rows = [r for r in rows if r["status"] == status_filter]
    # Latest top-up first; never-paid workspaces after, newest sign-up first.
    rows.sort(key=lambda r: r["_sort"], reverse=True)
    for r in rows:
        r.pop("_sort", None)

    result = paginated(rows[params.offset: params.offset + params.page_size], len(rows), params)
    result["counts"] = counts
    return result


def _window(column, since: Optional[datetime], until: Optional[datetime]) -> list:
    conditions = []
    if since is not None:
        conditions.append(column >= since)
    if until is not None:
        conditions.append(column < until)
    return conditions


async def revenue_between(
    db: AsyncSession, *, since: Optional[datetime], until: Optional[datetime]
) -> Dict[str, Any]:
    """Money in ``[since, until)`` (either end open), per currency.

    ``unused_credit`` / ``negative_balance`` are balances *now* whatever the
    window: a balance has no history to slice.
    """
    per: Dict[str, Dict[str, int]] = defaultdict(
        lambda: {"subscriptions": 0, "topups": 0, "refunds": 0, "payg_spent": 0, "unused_credit": 0, "negative_balance": 0}
    )

    paid_at = func.coalesce(Invoice.paid_at, Invoice.created_at)
    invoice_window = _window(paid_at, since, until)
    wallet_window = _window(WalletTransaction.created_at, since, until)
    invoice_rows = (
        await db.execute(
            # Grouped on the raw column: Postgres refuses a GROUP BY whose
            # expression carries its own bound parameter.
            select(Invoice.currency, func.coalesce(func.sum(Invoice.amount_paid), 0))
            .where(Invoice.status == "paid", Invoice.amount_paid > 0, *invoice_window)
            .group_by(Invoice.currency)
        )
    ).all()
    for currency, amount in invoice_rows:
        per[(currency or "usd").lower()]["subscriptions"] += int((Decimal(amount or 0) * 100).to_integral_value())

    wallet_rows = (
        await db.execute(
            select(
                func.lower(WalletTransaction.currency),
                WalletTransaction.type,
                func.coalesce(func.sum(WalletTransaction.amount_cents), 0),
            )
            .where(
                *wallet_window,
                WalletTransaction.type.in_((TXN_TOPUP, TXN_REFUND, TXN_USAGE, TXN_NUMBER_FEE)),
            )
            .group_by(func.lower(WalletTransaction.currency), WalletTransaction.type)
        )
    ).all()
    for currency, txn_type, cents in wallet_rows:
        t = per[currency or "usd"]
        cents = int(cents or 0)
        if txn_type == TXN_TOPUP:
            t["topups"] += cents
        elif txn_type == TXN_REFUND:
            t["refunds"] += cents  # negative = money given back
        else:
            t["payg_spent"] -= cents  # usage is stored negative

    balance_rows = (
        await db.execute(
            select(
                func.lower(Wallet.currency),
                func.coalesce(func.sum(case((Wallet.balance_cents > 0, Wallet.balance_cents), else_=0)), 0),
                func.coalesce(func.sum(case((Wallet.balance_cents < 0, Wallet.balance_cents), else_=0)), 0),
            ).group_by(func.lower(Wallet.currency))
        )
    ).all()
    for currency, positive, negative in balance_rows:
        per[currency or "usd"]["unused_credit"] += int(positive or 0)
        per[currency or "usd"]["negative_balance"] += int(negative or 0)

    # Workspaces that paid anything in the window.
    payers: Set[uuid.UUID] = set(
        (
            await db.execute(
                select(Invoice.organization_id).where(
                    Invoice.status == "paid", Invoice.amount_paid > 0, *invoice_window
                )
            )
        ).scalars().all()
    )
    topup_payers: Set[uuid.UUID] = set(
        (
            await db.execute(
                select(WalletTransaction.organization_id).where(
                    WalletTransaction.type == TXN_TOPUP, *wallet_window
                )
            )
        ).scalars().all()
    )

    currencies = []
    for currency, t in sorted(per.items()):
        cash = t["subscriptions"] + t["topups"] + t["refunds"]
        currencies.append(
            {
                "currency": currency,
                "cash_collected": _money(cash),
                "subscriptions": _money(t["subscriptions"]),
                "topups": _money(t["topups"]),
                "refunds": _money(-t["refunds"]),
                "payg_spent": _money(t["payg_spent"]),
                "unused_credit": _money(t["unused_credit"]),
                "negative_balance": _money(-t["negative_balance"]),
            }
        )
    # The currency with the most cash first, so the cards show the main one.
    currencies.sort(key=lambda c: (c["cash_collected"], c["unused_credit"]), reverse=True)
    if not currencies:
        currencies = [
            {
                "currency": "usd", "cash_collected": 0.0, "subscriptions": 0.0, "topups": 0.0,
                "refunds": 0.0, "payg_spent": 0.0, "unused_credit": 0.0, "negative_balance": 0.0,
            }
        ]

    return {
        "currencies": currencies,
        "paying_workspaces": len(payers | topup_payers),
        "topup_workspaces": len(topup_payers),
    }
