"""
Billing and subscription management endpoints.

Covers the whole lifecycle: pick a plan or start a card-free trial, convert that
trial into a paid subscription, move between plans, cancel and reactivate — plus
the read surface (``/entitlements``, ``/events``) the dashboard gates its UI on.

The endpoints here are deliberately exempt from the entitlement guard (see
``app.core.entitlement_guard.EXEMPT_PREFIXES``): an organization that has
stopped paying must always be able to reach the page where it can start again.
"""

import logging
from datetime import datetime
from typing import Dict, List, Literal, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, status, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, and_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_active_user, get_current_org_id, get_db
from app.models.user import User
from app.models.company import CompanyProfile
from app.models.subscription import (
    LIVE_STATUSES,
    PROVIDER_SOURCES,
    SOURCE_POLAR,
    SOURCE_STRIPE,
    SOURCE_TRIAL,
    SOURCE_WALLET,
    STATUS_ACTIVE,
    STATUS_CANCELED,
    STATUS_PAST_DUE,
    STATUS_TRIALING,
    SubscriptionPlan,
    Subscription,
    SubscriptionEvent,
    TrialGrant,
    UsageRecord,
    Invoice,
    PaymentFailure,
)
from app.services.billing import StripeService, catalog, get_stripe_service, get_usage_reader, events
from app.services.billing import polar_service, providers
from app.services.billing import prepaid, wallet as wallet_service, wallet_topups
from app.services.billing.stripe_service import utc_from_timestamp
from app.services.billing.entitlements import (
    get_entitlement_service,
    invalidate_entitlements,
)
# Shared with the Polar webhook, which converts trials the same way.
from app.services.billing.conversion import (  # noqa: F401 — re-exported for tests
    apply_paid_conversion,
    mark_onboarding_done as _mark_onboarding_done,
)
# Shared with invite-acceptance and workspace creation, which grant a trial the
# same way on a user's behalf when their workspace would otherwise never pass
# through this endpoint. See app.services.billing.trial for why.
from app.services.billing import trial as trial_service
from app.services.billing.trial import TrialUnavailable
from app.services.affiliates import coupons as affiliate_coupons
from app.core.time import UTCDatetime, utc_iso

logger = logging.getLogger(__name__)

router = APIRouter()

#: Routes that must stay reachable without a workspace context — carrier and
#: payment-provider webhooks, and the public embed surfaces. They live on their
#: own router so the authenticated router can carry a blanket permission guard
#: (see app.api.v1.api) without accidentally locking these out.
public_router = APIRouter()


def _require_checkout_provider(provider: str) -> None:
    """Refuse a checkout through a provider that is not the active one, or not ready.

    The admin console chooses where new money goes. A client still showing the
    other provider's checkout (an open tab from before the switch) is told to
    reload rather than being allowed to start a subscription on the wrong one.
    """
    active = providers.active_provider()
    if provider != active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Checkout now goes through {providers.LABELS[active]}. "
                "Reload the page and try again."
            ),
        )
    if not providers.is_ready(provider):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Payments are not available right now. Please try again shortly.",
        )


def _polar_http_error(exc: "polar_service.PolarError") -> HTTPException:
    code = status.HTTP_503_SERVICE_UNAVAILABLE if isinstance(exc, polar_service.PolarNotConfigured) else status.HTTP_502_BAD_GATEWAY
    return HTTPException(status_code=code, detail=exc.public_message)


#: A prepaid plan is not bought through a subscription checkout: there is
#: nothing recurring to charge. The dashboard opens the top-up dialog instead.
PREPAID_NO_CHECKOUT = (
    "This plan has no subscription to pay for. Add credit to your balance to start using it."
)


def _refuse_prepaid_checkout(plan: SubscriptionPlan) -> None:
    if wallet_service.plan_is_prepaid(plan):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"detail": PREPAID_NO_CHECKOUT, "code": "topup_required"},
        )


def _is_provider_billed(subscription: Subscription) -> bool:
    """Does a payment provider hold an object for this subscription?"""
    if subscription.source == SOURCE_POLAR:
        return bool(subscription.polar_subscription_id)
    return bool(subscription.stripe_subscription_id)


# ==================== Schemas ====================


class SubscriptionPlanResponse(BaseModel):
    """Subscription plan response."""

    id: uuid.UUID
    slug: Optional[str]
    tier: int
    name: str
    description: Optional[str]
    price_monthly: float
    price_yearly: Optional[float]
    included_minutes: int
    included_calls: int
    max_agents: int
    max_phone_numbers: int
    max_knowledge_bases: int
    overage_rate_per_minute: float
    overage_rate_per_call: float
    #: Marketing copy for the pricing card.
    features: dict
    #: Machine-readable capabilities, so the UI can show exactly which features
    #: an upgrade would unlock instead of guessing from the bullet list.
    entitlements: dict
    trial_days: int
    is_trialable: bool
    is_active: bool
    is_public: bool


class SubscriptionResponse(BaseModel):
    """Subscription response."""

    id: uuid.UUID
    plan_id: uuid.UUID
    plan_name: str
    status: str
    billing_period: str
    current_period_start: UTCDatetime
    current_period_end: UTCDatetime
    trial_end: Optional[UTCDatetime]
    canceled_at: Optional[UTCDatetime]
    current_period_minutes: int
    current_period_calls: int
    #: A downgrade queued for the end of the paid period, if any.
    scheduled_plan_id: Optional[uuid.UUID] = None
    scheduled_plan_name: Optional[str] = None


class UsageResponse(BaseModel):
    """Current usage response."""

    minutes_used: int
    minutes_included: int
    minutes_overage: int
    calls_used: int
    calls_included: int
    calls_overage: int
    estimated_overage_cost: float
    #: False on a trial: usage stops at the allowance instead of overflowing.
    overage_allowed: bool = False
    overage_rate_per_minute: float = 0.0
    #: Minutes on a premium model count this many times (1 = no premium rate).
    premium_multiplier: float = 1.0
    #: Pay As You Go: there is no allowance; minutes are paid from the wallet.
    prepaid: bool = False
    #: Price of a minute on a prepaid plan.
    rate_per_minute: float = 0.0
    #: What this period's calls have cost from the wallet so far.
    period_spend: float = 0.0


class InvoiceResponse(BaseModel):
    """Invoice response."""

    id: uuid.UUID
    invoice_number: Optional[str]
    status: str
    amount_due: float
    amount_paid: float
    total: float
    period_start: UTCDatetime
    period_end: UTCDatetime
    due_date: Optional[UTCDatetime]
    paid_at: Optional[UTCDatetime]
    invoice_pdf: Optional[str]
    hosted_invoice_url: Optional[str]


class CreateSubscriptionRequest(BaseModel):
    """Create subscription request."""

    plan_id: uuid.UUID = Field(..., description="Subscription plan ID")
    payment_method_id: str = Field(..., description="Stripe payment method ID")
    #: Kept only so older clients still parse. **Ignored** — the length of a
    #: trial is not the client's decision, and a client-chosen
    #: ``trial_period_days`` here was a way around the one-trial-per-account
    #: rule that ``POST /billing/trial`` enforces. Anything non-zero is refused
    #: rather than silently dropped, so a caller relying on it finds out.
    trial_days: int = Field(
        0, ge=0, le=30, deprecated=True, description="Deprecated — use POST /billing/trial"
    )


class UpdateSubscriptionRequest(BaseModel):
    """Update subscription request."""

    plan_id: uuid.UUID = Field(..., description="New plan ID")
    prorate: bool = Field(True, description="Prorate the change")


class UsageLimitsResponse(BaseModel):
    """Usage limits response."""

    has_active_subscription: bool
    within_limits: bool
    minutes_limit_reached: bool = False
    calls_limit_reached: bool = False


# ==================== Endpoints ====================


@public_router.get("/plans", response_model=List[SubscriptionPlanResponse])
async def list_subscription_plans(
    db: AsyncSession = Depends(get_db),
    include_inactive: bool = False,
):
    """
    List all available subscription plans.

    Args:
        db: Database session
        include_inactive: Include inactive plans

    Returns:
        List of subscription plans
    """
    query = select(SubscriptionPlan).where(SubscriptionPlan.is_public == True)
    if not include_inactive:
        query = query.where(SubscriptionPlan.is_active == True)

    query = query.order_by(SubscriptionPlan.sort_order, SubscriptionPlan.price_monthly)

    result = await db.execute(query)
    plans = result.scalars().all()

    return [
        SubscriptionPlanResponse(
            id=plan.id,
            slug=plan.slug,
            tier=plan.tier or 0,
            name=plan.name,
            description=plan.description,
            price_monthly=float(plan.price_monthly),
            price_yearly=float(plan.price_yearly) if plan.price_yearly else None,
            included_minutes=plan.included_minutes,
            included_calls=plan.included_calls,
            max_agents=plan.max_agents,
            max_phone_numbers=plan.max_phone_numbers,
            max_knowledge_bases=plan.max_knowledge_bases,
            overage_rate_per_minute=float(plan.overage_rate_per_minute),
            overage_rate_per_call=float(plan.overage_rate_per_call),
            features=plan.features or {},
            entitlements=plan.entitlements or catalog.entitlements_for_plan(plan.slug),
            trial_days=plan.trial_days or catalog.DEFAULT_TRIAL_DAYS,
            is_trialable=bool(plan.is_trialable),
            is_active=plan.is_active,
            is_public=plan.is_public,
        )
        for plan in plans
    ]


class TrialOfferResponse(BaseModel):
    """What a new card-free trial includes, for the public pricing page."""

    #: False when the admin has no plan with "Free trial allowed": no trial starts.
    available: bool = True
    days: int
    #: The plan a trial runs on when the customer doesn't pick one that offers it.
    plan_id: Optional[uuid.UUID] = None
    plan_name: Optional[str] = None
    #: ``catalog.TRIAL_ENTITLEMENTS`` limits; ``-1`` is unlimited.
    limits: Dict[str, int]
    #: Which checkout the pricing page should name ("stripe" or "polar").
    payment_provider: Optional[str]
    #: Free call credit the trial starts with, in dollars (1 credit = $1).
    free_credit: float = 0
    #: Price of a call minute paid from that credit (the Pay As You Go rate).
    per_minute: float = 0
    #: A card must be saved before the first call.
    card_required: bool = False


def _settings():
    from app.core.config import settings

    return settings


@public_router.get("/trial-offer", response_model=TrialOfferResponse)
async def get_trial_offer(db: AsyncSession = Depends(get_db)):
    """The trial a visitor would get today: whether there is one, the plan
    ``POST /billing/trial`` would pick, the length the admin set, and the
    trial's own limits."""
    plan = await trial_service.get_trial_plan(db, None)
    if plan is not None:
        days = plan.trial_days or catalog.DEFAULT_TRIAL_DAYS
    else:
        # Off: still report the length the admin last saved (it is written to
        # every plan), so switching the trial back on shows the same number.
        stored = (
            await db.execute(
                select(SubscriptionPlan.trial_days)
                .where(SubscriptionPlan.is_active == True)  # noqa: E712
                .order_by(SubscriptionPlan.tier.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        days = stored or catalog.DEFAULT_TRIAL_DAYS

    return TrialOfferResponse(
        available=plan is not None,
        days=days,
        plan_id=plan.id if plan else None,
        plan_name=plan.name if plan else None,
        limits={k: int(v) for k, v in catalog.TRIAL_ENTITLEMENTS["limits"].items()},
        payment_provider=providers.active_provider(),
        free_credit=wallet_service.from_cents(wallet_service.free_credit_cents()),
        per_minute=float(
            catalog.billing_config(
                wallet_service.plan_document(await wallet_service.prepaid_plan(db))
            ).get("per_minute")
            or 0
        ),
        card_required=bool(_settings().TRIAL_CARD_REQUIRED),
    )


@router.get("/subscription", response_model=Optional[SubscriptionResponse])
async def get_current_subscription(
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """
    Get current user's active subscription.

    Args:
        current_user: Current authenticated user
        db: Database session

    Returns:
        Current subscription or None
    """
    result = await db.execute(
        select(Subscription)
        .where(
            and_(
                Subscription.organization_id == org_id,
                Subscription.status.in_(LIVE_STATUSES),
            )
        )
        .order_by(Subscription.created_at.desc())
    )
    subscription = result.scalar_one_or_none()

    if not subscription:
        return None

    plan = await db.get(SubscriptionPlan, subscription.plan_id)
    return await _subscription_response_with_schedule(db, subscription, plan)


@router.post(
    "/subscription", response_model=SubscriptionResponse, status_code=status.HTTP_201_CREATED
)
async def create_subscription(
    request: CreateSubscriptionRequest,
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """
    Create a new subscription.

    Args:
        request: Subscription creation request
        current_user: Current authenticated user
        db: Database session
        stripe_service: Stripe service

    Returns:
        Created subscription
    """
    # Free trials are granted by POST /billing/trial and nowhere else, because
    # that is where the once-per-account rule lives. Honouring a client-supplied
    # trial length here would hand a fresh Stripe-side trial to an account whose
    # free trial has already run out — with no grant recorded to stop the next one.
    if request.trial_days:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "trial_days is no longer accepted here. Start a free trial with "
                "POST /billing/trial, which enforces one trial per account."
            ),
        )

    # Kept for older clients. It used to create the Stripe subscription through
    # its own path, which skipped the checks ``/checkout`` makes (a declined or
    # 3-D Secure card left an ``incomplete`` row; a running trial was not
    # converted). Both doors now go through the same code.
    return await checkout(
        CheckoutRequest(
            plan_id=request.plan_id,
            payment_method_id=request.payment_method_id,
            billing_period="monthly",
        ),
        current_user=current_user,
        org_id=org_id,
        db=db,
    )


@router.put("/subscription", response_model=SubscriptionResponse)
async def update_subscription(
    request: UpdateSubscriptionRequest,
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """
    Update subscription to a different plan.

    Args:
        request: Update request
        current_user: Current authenticated user
        db: Database session
        stripe_service: Stripe service

    Returns:
        Updated subscription
    """
    # Kept for older clients; ``prorate`` is ignored. Plan changes go through
    # change-plan, which defers downgrades to the end of the paid period and
    # works for every provider.
    return await change_plan(
        ChangePlanRequest(plan_id=request.plan_id),
        current_user=current_user,
        org_id=org_id,
        db=db,
    )


@router.delete("/subscription", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_subscription(
    immediate: bool = False,
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """
    Cancel the current subscription.

    Defaults to cancelling **at the end of the paid period** — the customer paid
    for that period and should keep it. ``immediate=true`` ends it now, which is
    also what a trial cancellation does since there is nothing paid to run out.
    """
    subscription = await _existing_live_subscription(db, org_id)
    if not subscription:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active subscription found",
        )

    now = datetime.utcnow()
    previous_status = subscription.status
    # Cancelling outright replaces a queued move to Pay As You Go: the customer
    # is leaving, not changing how they pay.
    if await prepaid.scheduled_prepaid_plan(db, subscription) is not None:
        subscription.scheduled_plan_id = None
    # Trials and staff comps have no provider object: they end here and now.
    trial_without_stripe = not _is_provider_billed(subscription)

    if trial_without_stripe:
        # No provider object to cancel. A trial the user walks away from ends now.
        subscription.status = STATUS_CANCELED
        subscription.canceled_at = now
        subscription.ended_at = now
        subscription.current_period_end = min(subscription.current_period_end, now)
    elif subscription.source == SOURCE_POLAR:
        try:
            await polar_service.cancel(subscription, immediate=immediate)
        except polar_service.PolarError as exc:
            raise _polar_http_error(exc)
        subscription.canceled_at = subscription.canceled_at or now
        if immediate:
            subscription.status = STATUS_CANCELED
            subscription.ended_at = now
            subscription.current_period_end = min(subscription.current_period_end, now)
            subscription.cancel_at_period_end = False
        else:
            subscription.cancel_at_period_end = True
    else:
        stripe_service = await get_stripe_service()
        await stripe_service.cancel_subscription(
            db=db, subscription_id=subscription.id, immediate=immediate
        )
        await db.refresh(subscription)
        subscription.canceled_at = subscription.canceled_at or now
        subscription.cancel_at_period_end = not immediate

    await events.record_event(
        db,
        organization_id=org_id,
        event_type=events.CANCELED,
        subscription=subscription,
        from_status=previous_status,
        to_status=subscription.status,
        actor_type=events.ACTOR_USER,
        actor_id=current_user.id,
        payload={
            "immediate": immediate or trial_without_stripe,
            "access_until": utc_iso(subscription.current_period_end),
        },
    )
    await db.commit()
    invalidate_entitlements(org_id)


@router.get("/usage", response_model=UsageResponse)
async def get_current_usage(
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
    # Reads local usage rows only, so it must not require Stripe to be
    # configured — see get_usage_reader.
    stripe_service: StripeService = Depends(get_usage_reader),
):
    """
    Get current billing period usage.

    Args:
        current_user: Current authenticated user
        db: Database session
        stripe_service: Stripe service

    Returns:
        Current usage statistics
    """
    # Get subscription
    result = await db.execute(
        select(Subscription).where(
            and_(
                Subscription.organization_id == org_id,
                Subscription.status.in_(LIVE_STATUSES),
            )
        )
    )
    subscription = result.scalar_one_or_none()
    if not subscription:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No active subscription found",
        )

    # Get usage
    usage = await stripe_service.get_current_usage(db=db, subscription_id=subscription.id)

    ent = await get_entitlement_service().resolve(db, org_id)

    from sqlalchemy import func

    # What this period's calls have been priced at, summed from the usage
    # rows: each was priced at the rate the plan had when the call ended, so
    # this is what the next invoice carries (prepaid: what the wallet paid).
    priced = await db.scalar(
        select(func.coalesce(func.sum(UsageRecord.total_amount), 0)).where(
            UsageRecord.subscription_id == subscription.id,
            UsageRecord.usage_type == "minutes",
            UsageRecord.created_at >= subscription.current_period_start,
        )
    )
    priced = round(float(priced or 0), 2)
    estimated_cost = priced if usage["overage_allowed"] and not ent.is_prepaid else 0.0
    period_spend = priced if ent.is_prepaid else 0.0

    return UsageResponse(
        minutes_used=usage["minutes_used"],
        minutes_included=usage["minutes_included"],
        minutes_overage=usage["minutes_overage"],
        calls_used=usage["calls_used"],
        calls_included=usage["calls_included"],
        calls_overage=usage["calls_overage"],
        estimated_overage_cost=estimated_cost,
        overage_allowed=usage["overage_allowed"],
        overage_rate_per_minute=usage["overage_rate_per_minute"],
        prepaid=ent.is_prepaid,
        rate_per_minute=float(ent.billing.get("per_minute") or 0) if ent.is_prepaid else 0.0,
        period_spend=period_spend,
        premium_multiplier=ent.premium_multiplier,
    )


@router.get("/usage/limits", response_model=UsageLimitsResponse)
async def check_usage_limits(
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
    # Reads local usage rows only, so it must not require Stripe to be
    # configured — see get_usage_reader.
    stripe_service: StripeService = Depends(get_usage_reader),
):
    """
    Check if organization is within usage limits.

    Args:
        current_user: Current authenticated user
        db: Database session
        stripe_service: Stripe service

    Returns:
        Usage limits status
    """
    limits = await stripe_service.check_usage_limits(
        db=db, organization_id=org_id
    )

    return UsageLimitsResponse(
        has_active_subscription=limits["has_active_subscription"],
        within_limits=limits["within_limits"],
        minutes_limit_reached=limits.get("minutes_limit_reached", False),
        calls_limit_reached=limits.get("calls_limit_reached", False),
    )


@router.get("/invoices", response_model=List[InvoiceResponse])
async def list_invoices(
    limit: int = 10,
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """
    List invoices for current organization.

    Args:
        limit: Maximum number of invoices to return
        current_user: Current authenticated user
        db: Database session

    Returns:
        List of invoices
    """
    result = await db.execute(
        select(Invoice)
        .where(Invoice.organization_id == org_id)
        .order_by(Invoice.created_at.desc())
        .limit(limit)
    )
    invoices = result.scalars().all()

    return [
        InvoiceResponse(
            id=invoice.id,
            invoice_number=invoice.invoice_number,
            status=invoice.status,
            amount_due=float(invoice.amount_due),
            amount_paid=float(invoice.amount_paid),
            total=float(invoice.total),
            period_start=invoice.period_start,
            period_end=invoice.period_end,
            due_date=invoice.due_date,
            paid_at=invoice.paid_at,
            invoice_pdf=invoice.invoice_pdf,
            hosted_invoice_url=invoice.hosted_invoice_url,
        )
        for invoice in invoices
    ]


@public_router.post("/webhooks/stripe", status_code=status.HTTP_200_OK)
async def stripe_webhook(
    request: Request,
    stripe_signature: str = Header(None, alias="stripe-signature"),
    db: AsyncSession = Depends(get_db),
    stripe_service: StripeService = Depends(get_stripe_service),
):
    """
    Handle Stripe webhook events.

    Args:
        request: FastAPI request
        stripe_signature: Stripe signature header
        db: Database session
        stripe_service: Stripe service

    Returns:
        Success response
    """
    if not stripe_signature:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing stripe-signature header",
        )

    # Get raw payload
    payload = await request.body()

    # Verify signature
    try:
        event = stripe_service.verify_webhook_signature(payload, stripe_signature)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid signature"
        )

    # Handle event
    success = await stripe_service.handle_webhook_event(db=db, event=event)

    if not success:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to process webhook",
        )

    # A payment finished after 3-D Secure whose browser never called back.
    await adopt_paid_stripe_subscription(db, event)

    # Wallet top-ups, and the refunds and disputes that reverse them. Run for
    # every delivery, repeats included: each effect is idempotent in the wallet
    # ledger, so a retry completes a credit that failed the first time instead
    # of being skipped as "already processed".
    try:
        await wallet_topups.apply_stripe_event(db, event)
    except Exception as exc:
        await db.rollback()
        logger.error(f"Wallet handling of Stripe event {event.get('id')} failed: {exc}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to process webhook",
        )

    return {"status": "success"}


# ==================== Onboarding: trial + checkout ====================


class BillingConfigResponse(BaseModel):
    """Public payment configuration for the frontend."""

    #: Stripe publishable key; only meaningful while Stripe is the provider.
    publishable_key: Optional[str]
    #: Can the active provider take a payment right now?
    configured: bool
    #: ``stripe`` | ``polar`` — where new checkouts go.
    provider: str = "stripe"
    #: ``card``: collect the card in-app (Stripe). ``hosted``: redirect to the
    #: provider's own checkout page (Polar).
    checkout_mode: str = "card"


class StartTrialRequest(BaseModel):
    """Start a free trial (no card required)."""

    plan_id: Optional[uuid.UUID] = Field(
        None, description="Optional plan to trial; defaults to the trialable plan"
    )
    billing_period: Literal["monthly", "yearly"] = Field(
        "monthly",
        description="monthly | yearly",
    )


class CheckoutRequest(BaseModel):
    """Activate a paid subscription from the billing page."""

    plan_id: uuid.UUID = Field(..., description="Selected subscription plan")
    payment_method_id: str = Field(..., description="Stripe PaymentMethod id (pm_…)")
    billing_period: Literal["monthly", "yearly"] = Field(
        "monthly",
        description="monthly | yearly",
    )
    #: An affiliate coupon code. Checked server-side against the plan's period.
    coupon_code: Optional[str] = Field(None, max_length=60)


class ChangePlanRequest(BaseModel):
    """Move between paid plans."""

    plan_id: uuid.UUID = Field(..., description="Plan to move to")


class EntitlementsResponse(BaseModel):
    """Everything the dashboard needs to render the current billing state."""

    status: str
    plan_id: Optional[uuid.UUID]
    plan_slug: Optional[str]
    plan_name: Optional[str]
    plan_tier: int
    source: Optional[str]
    billing_period: Optional[str]

    is_live: bool
    is_read_only: bool
    is_trial: bool
    in_grace: bool
    has_subscription: bool

    trial_end: Optional[UTCDatetime]
    days_remaining: Optional[int]
    trial_expiring_soon: bool
    grace_period_end: Optional[UTCDatetime]
    grace_days_remaining: Optional[int]
    current_period_end: Optional[UTCDatetime]
    cancel_at_period_end: bool

    features: List[str]
    limits: dict
    usage: dict
    overage_allowed: bool

    #: May this caller still start a free trial? Presentation only — the server
    #: re-checks on ``POST /billing/trial`` — but without it the UI offers a
    #: button whose only possible outcome is a 409.
    trial_available: bool = False
    #: The trial has been used up (by this workspace or this person). Distinct
    #: from ``not trial_available``, which is also false while a trial is *running*.
    trial_used: bool = False

    #: Calls are paid for from the wallet below: Pay As You Go, or a free
    #: trial running on free credit (then ``trial_credit`` is true as well).
    prepaid: bool = False
    #: A free trial paying for calls from its free credit. Not Pay As You Go.
    trial_credit: bool = False
    #: Calls are blocked until a card is saved (free trial).
    card_required: bool = False
    #: The workspace's wallet balance, or ``None`` when it has never had one.
    wallet_balance: Optional[float] = None
    #: Prepaid and under the low-balance threshold (but not empty).
    wallet_low: bool = False
    #: Prepaid and unable to pay for a call minute: calls are blocked.
    wallet_empty: bool = False
    #: The paid subscription ends at the period end and the workspace then
    #: moves to Pay As You Go, rather than being cancelled.
    switching_to_prepaid: bool = False
    #: Minutes on a premium AI model count this many times (1 = no difference).
    premium_multiplier: float = 1.0


class SubscriptionEventResponse(BaseModel):
    """One entry from the subscription history."""

    id: uuid.UUID
    event_type: str
    from_status: Optional[str]
    to_status: Optional[str]
    actor_type: str
    created_at: UTCDatetime
    payload: dict


@public_router.get("/config", response_model=BillingConfigResponse)
async def get_billing_config():
    """Which provider checkout uses, and what the frontend needs to start it."""
    from app.core.config import settings

    provider = providers.active_provider()
    return BillingConfigResponse(
        publishable_key=settings.STRIPE_PUBLISHABLE_KEY if provider == providers.STRIPE else None,
        configured=providers.is_ready(provider),
        provider=provider,
        checkout_mode="hosted" if provider == providers.POLAR else "card",
    )


@router.get("/entitlements", response_model=EntitlementsResponse)
async def get_entitlements(
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
    refresh: bool = False,
):
    """What this organization may do right now, plus how much of it is left.

    The dashboard hydrates from this once and gates its UI on the result. The
    server enforces the same entitlements independently — this is presentation
    data, never the security boundary.

    Pass ``refresh=true`` immediately after a checkout, so the caller does not
    land on the dashboard still rendering the pre-upgrade state.
    """
    service = get_entitlement_service()
    ent = await service.resolve(db, org_id, fresh=refresh)
    ent = ent.with_usage(await service.usage_snapshot(db, org_id))

    # Only worth asking when there is nothing live to lose: an organization
    # that is running does not need a trial, so the common case costs no extra
    # queries at all.
    trial_used = False
    if not ent.is_live:
        trial_used = await _trial_already_used(db, current_user, org_id) is not None

    # The balance is read fresh on every call: it moves with each phone call,
    # and the entitlement cache above must never be what decides "low".
    wallet = await wallet_service.get_wallet(db, org_id)
    wallet_balance = wallet_service.from_cents(wallet.balance_cents) if wallet else None
    wallet_low = wallet_empty = False
    if ent.is_prepaid:
        cents = int(wallet.balance_cents) if wallet else 0
        affordable = wallet_service.minutes_affordable(cents, ent.billing)
        wallet_empty = affordable is not None and affordable < 1
        wallet_low = not wallet_empty and cents < wallet_service.to_cents(
            ent.billing.get("low_balance") or 0
        )

    switching_to_prepaid = False
    if ent.cancel_at_period_end and ent.subscription_id:
        live = await db.get(Subscription, ent.subscription_id)
        switching_to_prepaid = await prepaid.scheduled_prepaid_plan(db, live) is not None

    return EntitlementsResponse(
        status=ent.status,
        plan_id=ent.plan_id,
        plan_slug=ent.plan_slug,
        plan_name=ent.plan_name,
        plan_tier=ent.plan_tier,
        source=ent.source,
        billing_period=ent.billing_period,
        is_live=ent.is_live,
        is_read_only=ent.is_read_only,
        is_trial=ent.is_trial,
        in_grace=ent.in_grace,
        has_subscription=ent.has_subscription,
        trial_end=ent.trial_end,
        days_remaining=ent.days_remaining,
        trial_expiring_soon=ent.trial_expiring_soon,
        grace_period_end=ent.grace_period_end,
        grace_days_remaining=ent.grace_days_remaining,
        current_period_end=ent.current_period_end,
        cancel_at_period_end=ent.cancel_at_period_end,
        features=sorted(ent.features),
        limits=dict(ent.limits),
        usage=dict(ent.usage),
        overage_allowed=ent.overage_allowed,
        trial_available=not ent.is_live and not trial_used,
        trial_used=trial_used,
        prepaid=ent.is_prepaid,
        trial_credit=ent.is_trial_credit,
        card_required=ent.requires_card and not (wallet and wallet.stripe_payment_method_id),
        wallet_balance=wallet_balance,
        wallet_low=wallet_low,
        wallet_empty=wallet_empty,
        switching_to_prepaid=switching_to_prepaid,
        premium_multiplier=ent.premium_multiplier,
    )


@router.get("/events", response_model=List[SubscriptionEventResponse])
async def list_subscription_events(
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
    limit: int = 50,
):
    """The subscription history for this organization, newest first.

    Support and finance use this to answer "why is this account in this state?";
    it is append-only, so it is the one record that cannot have been overwritten
    by a later transition.
    """
    result = await db.execute(
        select(SubscriptionEvent)
        .where(SubscriptionEvent.organization_id == org_id)
        .order_by(SubscriptionEvent.created_at.desc())
        .limit(min(limit, 200))
    )
    return [
        SubscriptionEventResponse(
            id=event.id,
            event_type=event.event_type,
            from_status=event.from_status,
            to_status=event.to_status,
            actor_type=event.actor_type,
            created_at=event.created_at,
            payload=event.payload or {},
        )
        for event in result.scalars().all()
    ]


# The plan-selection and trial-eligibility logic below is shared with
# invite-acceptance and workspace creation (app.services.billing.trial), which
# grant a trial the same way on a user's behalf. These wrappers keep every
# existing call site in this file unchanged.


async def _get_trial_plan(
    db: AsyncSession, plan_id: Optional[uuid.UUID]
) -> SubscriptionPlan:
    plan = await trial_service.get_trial_plan(db, plan_id)
    if plan is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No subscription plans are available",
        )
    return plan


async def _existing_live_subscription(
    db: AsyncSession, org_id: uuid.UUID
) -> Optional[Subscription]:
    return await trial_service.existing_live_subscription(db, org_id)


async def _trial_already_used(
    db: AsyncSession, user: User, organization_id: uuid.UUID
) -> Optional[str]:
    return await trial_service.trial_already_used(db, user, organization_id)


def _subscription_response(
    subscription: Subscription, plan: Optional[SubscriptionPlan]
) -> SubscriptionResponse:
    return SubscriptionResponse(
        id=subscription.id,
        plan_id=subscription.plan_id,
        plan_name=plan.name if plan else "Unknown",
        status=subscription.status,
        billing_period=subscription.billing_period,
        current_period_start=subscription.current_period_start,
        current_period_end=subscription.current_period_end,
        trial_end=subscription.trial_end,
        canceled_at=subscription.canceled_at,
        current_period_minutes=subscription.current_period_minutes,
        current_period_calls=subscription.current_period_calls,
    )


async def _subscription_response_with_schedule(
    db: AsyncSession, subscription: Subscription, plan: Optional[SubscriptionPlan]
) -> SubscriptionResponse:
    response = _subscription_response(subscription, plan)
    if subscription.scheduled_plan_id:
        scheduled = await db.get(SubscriptionPlan, subscription.scheduled_plan_id)
        response.scheduled_plan_id = subscription.scheduled_plan_id
        response.scheduled_plan_name = scheduled.name if scheduled else None
    return response


@router.post(
    "/trial", response_model=SubscriptionResponse, status_code=status.HTTP_201_CREATED
)
async def start_free_trial(
    request: StartTrialRequest,
    http_request: Request,
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """
    Start a free trial without requiring payment details.

    Records a ``trialing`` subscription with a real end date, marks onboarding
    complete, and lets the user reach the dashboard. Works with Stripe entirely
    unconfigured — a card-free trial has no Stripe object, which is why
    ``stripe_subscription_id`` is nullable rather than being given a fake id.

    The trial genuinely ends: the entitlement resolver compares ``trial_end`` to
    the clock on every request, and the reconciler moves the row through grace
    to expired and sends the notices.
    """
    try:
        subscription = await trial_service.grant_trial(
            db,
            organization_id=org_id,
            user=current_user,
            plan_id=request.plan_id,
            billing_period=request.billing_period,
            signup_ip=http_request.client.host if http_request.client else None,
        )
    except TrialUnavailable as exc:
        status_code = (
            status.HTTP_404_NOT_FOUND
            if exc.reason == "no_plan_available"
            else status.HTTP_409_CONFLICT
        )
        if status_code == status.HTTP_409_CONFLICT:
            logger.info(
                "Refused a second trial for user %s in org %s (%s)",
                current_user.id,
                org_id,
                exc.reason,
            )
        raise HTTPException(status_code=status_code, detail=exc.detail)

    try:
        await db.commit()
    except IntegrityError:
        # The partial unique index caught a concurrent trial start. Whichever
        # request won, the caller now has exactly one trial.
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This workspace already has an active subscription or trial",
        )

    plan = await db.get(SubscriptionPlan, subscription.plan_id)
    await db.refresh(subscription)
    invalidate_entitlements(org_id)

    return _subscription_response(subscription, plan)


#: Stripe subscription statuses that mean the customer is paid up and running.
#: Anything else back from ``Subscription.create`` means the money did not move —
#: a card needing 3-D Secure comes back ``incomplete``, a declined one
#: ``incomplete_expired``.
STRIPE_LIVE_STATUSES = frozenset({"active", "trialing", "past_due"})


def _latest_payment_intent(stripe_subscription):
    """The PaymentIntent behind a subscription's first invoice, if expanded."""
    invoice = getattr(stripe_subscription, "latest_invoice", None)
    if invoice is None or isinstance(invoice, str):
        return None
    intent = getattr(invoice, "payment_intent", None)
    return None if intent is None or isinstance(intent, str) else intent


def _stripe_billing_period(stripe_subscription) -> str:
    """``monthly`` | ``yearly``, read from the price Stripe is charging."""
    try:
        interval = stripe_subscription["items"]["data"][0]["price"]["recurring"]["interval"]
    except (KeyError, IndexError, TypeError):
        interval = None
    return "yearly" if interval == "year" else "monthly"


def _payment_not_completed(payment_intent) -> HTTPException:
    """402 for a checkout that took no money, in words the customer can act on."""
    declined = getattr(getattr(payment_intent, "last_payment_error", None), "message", None)
    intent_status = getattr(payment_intent, "status", None)
    if intent_status == "requires_action":
        reason = "your bank's verification was not completed"
    elif declined:
        reason = declined.rstrip(".")
    else:
        reason = "the payment could not be completed"
    return HTTPException(
        status_code=status.HTTP_402_PAYMENT_REQUIRED,
        detail=(
            f"Your card was not charged — {reason}. "
            "Nothing has changed on your account. Try again or use a different card."
        ),
    )


async def _discard_unpaid_stripe_subscription(stripe_subscription_id: str, org_id) -> None:
    """Remove a Stripe subscription that never took a payment. Best effort."""
    import asyncio
    import stripe

    try:
        await asyncio.to_thread(stripe.Subscription.delete, stripe_subscription_id)
    except Exception as exc:  # pragma: no cover - best effort cleanup
        logger.warning(
            f"Could not clean up unpaid Stripe subscription "
            f"{stripe_subscription_id} for org {org_id}: {exc}"
        )


async def _activate_stripe_subscription(
    db: AsyncSession,
    *,
    org_id: uuid.UUID,
    plan: SubscriptionPlan,
    stripe_subscription,
    billing_period: str,
    actor: Optional[User],
) -> Subscription:
    """Record a paid Stripe subscription as this workspace's plan.

    Shared by the three ways a payment can be learned of: straight from
    checkout, from ``/checkout/confirm`` after 3-D Secure, and from the webhook
    when the browser never came back. A trialing, grace or expired subscription
    is converted **in place**; only a workspace with no subscription at all gets
    a new row. Calling it again for the same Stripe subscription is a no-op, so
    the confirm call and the webhook cannot both apply it.

    ``actor`` is the person who paid, or None when Stripe told us.
    """
    # Locked: /checkout/confirm and the webhook can arrive together.
    result = await db.execute(
        select(Subscription)
        .where(Subscription.organization_id == org_id)
        .order_by(Subscription.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    existing = result.scalar_one_or_none()
    live = await _existing_live_subscription(db, org_id)
    if live is not None:
        existing = live

    if existing is not None and existing.stripe_subscription_id == stripe_subscription.id:
        return existing

    # Stripe can still say ``incomplete`` for a moment after the charge went
    # through; callers only get here once the payment is certain.
    stripe_status = (
        stripe_subscription.status
        if stripe_subscription.status in STRIPE_LIVE_STATUSES
        else STATUS_ACTIVE
    )
    stripe_customer_id = stripe_subscription.customer
    if not isinstance(stripe_customer_id, str):
        stripe_customer_id = stripe_customer_id.id
    now = datetime.utcnow()
    period_start = utc_from_timestamp(stripe_subscription.current_period_start)
    period_end = utc_from_timestamp(stripe_subscription.current_period_end)
    actor_fields = (
        {"actor_type": events.ACTOR_USER, "actor_id": actor.id}
        if actor is not None
        else {"actor_type": events.ACTOR_STRIPE}
    )

    if existing is not None:
        # Convert in place: the trial ends here and the paid plan takes over.
        previous_status = existing.status
        converting_trial = apply_paid_conversion(
            existing,
            plan,
            stripe_subscription_id=stripe_subscription.id,
            stripe_customer_id=stripe_customer_id,
            stripe_status=stripe_status,
            billing_period=billing_period,
            period_start=period_start,
            period_end=period_end,
            now=now,
        )
        subscription = existing

        await events.record_event(
            db,
            organization_id=org_id,
            event_type=events.TRIAL_CONVERTED if converting_trial else events.ACTIVATED,
            subscription=subscription,
            from_status=previous_status,
            to_status=subscription.status,
            to_plan_id=plan.id,
            **actor_fields,
        )

        if converting_trial:
            grants = await db.execute(
                select(TrialGrant).where(TrialGrant.organization_id == org_id)
            )
            for grant in grants.scalars().all():
                grant.converted = True
    else:
        # First subscription for this workspace.
        subscription = Subscription(
            organization_id=org_id,
            plan_id=plan.id,
            stripe_subscription_id=stripe_subscription.id,
            stripe_customer_id=stripe_customer_id,
            status=stripe_status,
            source=SOURCE_STRIPE,
            billing_period=billing_period,
            current_period_start=period_start,
            current_period_end=period_end,
        )
        db.add(subscription)
        try:
            await db.flush()
        except IntegrityError:
            # The other witness (confirm call or webhook) inserted it first.
            await db.rollback()
            result = await db.execute(
                select(Subscription).where(
                    Subscription.stripe_subscription_id == stripe_subscription.id
                )
            )
            winner = result.scalar_one_or_none()
            if winner is None:
                raise
            return winner
        await events.record_event(
            db,
            organization_id=org_id,
            event_type=events.ACTIVATED,
            subscription=subscription,
            to_status=subscription.status,
            to_plan_id=plan.id,
            **actor_fields,
        )

    await _mark_onboarding_done(db, org_id)
    await db.commit()
    await db.refresh(subscription)
    invalidate_entitlements(org_id)

    latest_invoice = getattr(stripe_subscription, "latest_invoice", None)
    if latest_invoice is not None and not isinstance(latest_invoice, str):
        stripe_service = await get_stripe_service()
        await stripe_service.record_affiliate_commission(db, subscription, latest_invoice)
        await db.commit()

    to_email = actor.email if actor is not None else await _owner_email(db, org_id)
    if to_email:
        try:
            import asyncio

            from app.services.email.service import email_service
            from app.core.config import settings

            base = (settings.FRONTEND_URL or "").rstrip("/")
            asyncio.create_task(
                email_service.send_subscription_confirmation(
                    to_email=to_email,
                    plan_name=plan.name,
                    action_url=f"{base}/dashboard/settings/billing",
                )
            )
        except Exception as exc:
            logger.error(f"Failed to send subscription confirmation email: {exc}")

    return subscription


async def _owner_email(db: AsyncSession, org_id: uuid.UUID) -> Optional[str]:
    from app.models.user import Organization

    result = await db.execute(
        select(User.email)
        .join(Organization, Organization.owner_id == User.id)
        .where(Organization.id == org_id)
    )
    return result.scalar_one_or_none()


async def adopt_paid_stripe_subscription(db: AsyncSession, event) -> None:
    """Activate a paid checkout whose browser never reported back.

    After 3-D Secure the browser calls ``/checkout/confirm``. If the tab was
    closed, the connection dropped or the bank redirected away, the customer
    has paid and nothing here knows. Stripe's webhook is the second witness:
    a paid subscription that carries our checkout metadata but matches no row
    is activated here, exactly as the confirm call would have done.

    Never raises — a problem here must not make Stripe retry the whole event.
    """
    import asyncio
    import stripe

    from app.services.billing.stripe_service import invoice_subscription_id

    try:
        event_type = event["type"]
        data = event["data"]["object"]
        if event_type == "invoice.paid":
            stripe_id = invoice_subscription_id(data)
        elif event_type == "customer.subscription.updated":
            stripe_id = data.get("id")
        else:
            return
        if not stripe_id:
            return

        known = await db.execute(
            select(Subscription.id).where(Subscription.stripe_subscription_id == stripe_id)
        )
        if known.first() is not None:
            return

        stripe_subscription = await asyncio.to_thread(
            stripe.Subscription.retrieve, stripe_id, expand=["latest_invoice.payment_intent"]
        )
        metadata = getattr(stripe_subscription, "metadata", None) or {}
        if stripe_subscription.status != "active":
            return
        try:
            org_id = uuid.UUID(str(metadata.get("organization_id")))
            plan = await db.get(SubscriptionPlan, uuid.UUID(str(metadata.get("plan_id"))))
        except (ValueError, TypeError):
            return
        if plan is None:
            return

        # A workspace a provider already bills is not overwritten by a stray
        # second subscription; that needs a person to look at it.
        current = await _existing_live_subscription(db, org_id)
        if (
            current is not None
            and current.status in (STATUS_ACTIVE, STATUS_PAST_DUE)
            and _is_provider_billed(current)
        ):
            logger.error(
                f"Paid Stripe subscription {stripe_id} for org {org_id} matches no row, "
                f"and the workspace is already billed. Needs a manual look."
            )
            return

        await _activate_stripe_subscription(
            db,
            org_id=org_id,
            plan=plan,
            stripe_subscription=stripe_subscription,
            billing_period=_stripe_billing_period(stripe_subscription),
            actor=None,
        )
        logger.info(f"Activated Stripe subscription {stripe_id} for org {org_id} from its webhook.")
        if event_type == "invoice.paid":
            # The invoice was skipped a moment ago for want of a subscription row.
            stripe_service = await get_stripe_service()
            await stripe_service.sync_invoice(db, data["id"])
    except Exception as exc:
        await db.rollback()
        logger.error(f"Could not adopt paid Stripe subscription from webhook: {exc}", exc_info=True)


@router.post(
    "/checkout", response_model=SubscriptionResponse, status_code=status.HTTP_201_CREATED
)
async def checkout(
    request: CheckoutRequest,
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """
    Activate a paid subscription, or convert a free trial into one.

    Handles both entry points, because they are the same act from the customer's
    side. A trialing, grace or expired trial is converted **in place** — the same
    row gains the Stripe ids and flips to ``active`` — rather than inserting a
    second subscription. That keeps the one-live-subscription constraint
    satisfied and preserves the trial→paid link that conversion reporting needs.
    """
    import asyncio
    import stripe

    _require_checkout_provider(providers.STRIPE)
    stripe_service = await get_stripe_service()

    result = await db.execute(
        select(SubscriptionPlan).where(SubscriptionPlan.id == request.plan_id)
    )
    plan = result.scalar_one_or_none()
    if not plan:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found"
        )
    _refuse_prepaid_checkout(plan)

    # The row we may be converting: a live trial, or the most recent lapsed one.
    existing = await _existing_live_subscription(db, org_id)
    if existing is None:
        result = await db.execute(
            select(Subscription)
            .where(Subscription.organization_id == org_id)
            .order_by(Subscription.created_at.desc())
            .limit(1)
        )
        existing = result.scalar_one_or_none()

    # Same rule as the Polar checkout: only a subscription a provider is
    # already billing blocks a new one. A staff comp converts in place.
    if (
        existing is not None
        and existing.status in (STATUS_ACTIVE, STATUS_PAST_DUE)
        and _is_provider_billed(existing)
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This workspace already has an active subscription. "
                "Use change-plan to move between plans."
            ),
        )

    # 1. Customer
    stripe_customer_id = await stripe_service.create_customer(
        email=current_user.email,
        name=current_user.full_name or current_user.email,
        organization_id=org_id,
    )

    # 2. Attach payment method + set as default
    await asyncio.to_thread(
        stripe.PaymentMethod.attach,
        request.payment_method_id,
        customer=stripe_customer_id,
    )
    await asyncio.to_thread(
        stripe.Customer.modify,
        stripe_customer_id,
        invoice_settings={"default_payment_method": request.payment_method_id},
    )

    # 3. Resolve a price for the chosen interval. Never trust a client-supplied
    #    amount — the price is looked up from the plan, server-side.
    price_id = await stripe_service.ensure_stripe_price(
        db=db, plan=plan, billing_period=request.billing_period
    )

    # 3a. An affiliate coupon becomes a Stripe coupon on the subscription, so
    #     the invoice (and the affiliate's commission) is already net of it.
    #     Committed now: the referral stands even if the card is then declined.
    coupon_params: dict = {}
    coupon_code = (request.coupon_code or "").strip()
    if coupon_code:
        quote = await _apply_coupon(db, coupon_code, org_id, current_user, request.billing_period)
        coupon_params["coupon"] = await affiliate_coupons.stripe_coupon_id(quote.affiliate)
        coupon_code = quote.code
        await db.commit()

    # 4. Create the Stripe subscription. No ``trial_period_days``: any trial the
    #    customer had was ours, ran on our clock, and has already been used.
    stripe_subscription = await asyncio.to_thread(
        stripe.Subscription.create,
        customer=stripe_customer_id,
        items=[{"price": price_id}],
        expand=["latest_invoice.payment_intent"],
        metadata={"organization_id": str(org_id), "plan_id": str(plan.id), "coupon_code": coupon_code},
        idempotency_key=f"checkout:{org_id}:{plan.id}:{request.payment_method_id}:{coupon_code}",
        **coupon_params,
    )

    # 4a. Never convert onto a subscription Stripe has not actually started.
    #     ``incomplete`` is in neither LIVE_STATUSES nor RUNTIME_STATUSES —
    #     writing it onto the row would resolve the workspace to EXPIRED
    #     entitlements: every feature off, every limit zero, read-only. That is
    #     strictly worse than the trial the customer walked in with, and the
    #     trial cannot be started again. So their subscription stays untouched
    #     until the money has actually moved.
    if stripe_subscription.status not in STRIPE_LIVE_STATUSES:
        payment_intent = _latest_payment_intent(stripe_subscription)
        client_secret = getattr(payment_intent, "client_secret", None)
        if getattr(payment_intent, "status", None) == "requires_action" and client_secret:
            # The bank wants the cardholder to approve the payment (3-D Secure).
            # That is not a failure: hand the browser what it needs to show the
            # bank's prompt, and activate in /checkout/confirm once it is done.
            logger.info(
                f"Checkout for org {org_id} needs cardholder authentication "
                f"(Stripe subscription {stripe_subscription.id})."
            )
            return JSONResponse(
                status_code=status.HTTP_202_ACCEPTED,
                content={
                    "requires_action": True,
                    "client_secret": client_secret,
                    "stripe_subscription_id": stripe_subscription.id,
                },
            )
        await _discard_unpaid_stripe_subscription(stripe_subscription.id, org_id)
        logger.warning(
            f"Checkout for org {org_id} left Stripe subscription in "
            f"'{stripe_subscription.status}'; subscription unchanged."
        )
        raise _payment_not_completed(payment_intent)

    subscription = await _activate_stripe_subscription(
        db,
        org_id=org_id,
        plan=plan,
        stripe_subscription=stripe_subscription,
        billing_period=request.billing_period,
        actor=current_user,
    )
    return _subscription_response(subscription, plan)


class CheckoutConfirmRequest(BaseModel):
    """Finish a checkout whose card needed the bank's approval."""

    stripe_subscription_id: str = Field(..., min_length=4, max_length=255, pattern=r"^sub_")


@router.post("/checkout/confirm", response_model=SubscriptionResponse)
async def confirm_checkout(
    request: CheckoutConfirmRequest,
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """
    Second half of a checkout that needed 3-D Secure.

    The browser calls this after the bank's prompt closes, whichever way it
    went. Nothing the browser says is trusted: the subscription is re-read from
    Stripe, must belong to this workspace, and is only activated if Stripe says
    the payment went through. If it did not, the unpaid Stripe subscription is
    removed so it cannot linger, and the workspace is left exactly as it was.
    """
    import asyncio
    import stripe

    await get_stripe_service()

    try:
        stripe_subscription = await asyncio.to_thread(
            stripe.Subscription.retrieve,
            request.stripe_subscription_id,
            expand=["latest_invoice.payment_intent"],
        )
    except stripe.error.InvalidRequestError:
        stripe_subscription = None
    metadata = getattr(stripe_subscription, "metadata", None) or {}
    # 404 for someone else's subscription too: never confirm that an id exists.
    if stripe_subscription is None or metadata.get("organization_id") != str(org_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Checkout not found")

    payment_intent = _latest_payment_intent(stripe_subscription)
    if stripe_subscription.status not in STRIPE_LIVE_STATUSES:
        # The charge can succeed a moment before Stripe flips the subscription.
        for _ in range(3):
            if getattr(payment_intent, "status", None) != "succeeded":
                break
            await asyncio.sleep(1)
            stripe_subscription = await asyncio.to_thread(
                stripe.Subscription.retrieve,
                request.stripe_subscription_id,
                expand=["latest_invoice.payment_intent"],
            )
            payment_intent = _latest_payment_intent(stripe_subscription)
            if stripe_subscription.status in STRIPE_LIVE_STATUSES:
                break

    paid = getattr(payment_intent, "status", None) == "succeeded"
    if stripe_subscription.status not in STRIPE_LIVE_STATUSES and not paid:
        await _discard_unpaid_stripe_subscription(stripe_subscription.id, org_id)
        raise _payment_not_completed(payment_intent)

    plan = None
    try:
        plan = await db.get(SubscriptionPlan, uuid.UUID(str(metadata.get("plan_id"))))
    except (ValueError, TypeError):
        pass
    if plan is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found")

    subscription = await _activate_stripe_subscription(
        db,
        org_id=org_id,
        plan=plan,
        stripe_subscription=stripe_subscription,
        billing_period=_stripe_billing_period(stripe_subscription),
        actor=current_user,
    )
    return _subscription_response(subscription, plan)


@router.post("/subscription/change-plan", response_model=SubscriptionResponse)
async def change_plan(
    request: ChangePlanRequest,
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """
    Move between paid plans.

    **Upgrades apply immediately** and Stripe prorates the difference — the
    customer is paying more, so they should get the capacity at once.

    **Downgrades take effect at the end of the paid period**, because the
    customer already paid for the capacity they currently have. Before accepting
    one we check the workspace actually *fits* the smaller plan and refuse with
    an explicit list of what is over the limit. Silently deleting a customer's
    agents to make a downgrade fit would be indefensible.
    """
    subscription = await _existing_live_subscription(db, org_id)
    if subscription is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No active subscription found"
        )

    result = await db.execute(
        select(SubscriptionPlan).where(SubscriptionPlan.id == request.plan_id)
    )
    target = result.scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found")

    if target.id == subscription.plan_id and subscription.scheduled_plan_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"You're already on {target.name}",
        )

    result = await db.execute(
        select(SubscriptionPlan).where(SubscriptionPlan.id == subscription.plan_id)
    )
    current_plan = result.scalar_one_or_none()
    target_prepaid = wallet_service.plan_is_prepaid(target)
    # Moving to Pay As You Go is never an upgrade, whatever tier it was given:
    # it waits for the end of the paid period and the workspace has to fit it.
    is_upgrade = not target_prepaid and target.tier >= (current_plan.tier if current_plan else 0)

    if not is_upgrade:
        conflicts = await _downgrade_conflicts(db, org_id, target)
        if conflicts:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "detail": (
                        f"Your workspace uses more than {target.name} allows. "
                        "Remove the items listed before downgrading."
                    ),
                    "code": "downgrade_blocked",
                    "conflicts": conflicts,
                },
            )

    previous_plan_id = subscription.plan_id
    provider_billed = _is_provider_billed(subscription)
    # Re-choosing the current plan while a downgrade is queued cancels the
    # downgrade: the customer keeps the plan they have, and the provider is
    # told to keep billing it.
    undo_scheduled = target.id == subscription.plan_id

    # ---- Pay As You Go ----
    # Three cases the plan-to-plan logic below does not cover, because one side
    # of the move has no provider subscription at all.
    queued_prepaid = await prepaid.scheduled_prepaid_plan(db, subscription)

    if not provider_billed and target_prepaid:
        # A trial, a lapsed account or a staff comp: Pay As You Go starts with
        # a top-up, which is what activates it. Nothing to change here.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"detail": PREPAID_NO_CHECKOUT, "code": "topup_required"},
        )

    if (
        not provider_billed
        and subscription.source == SOURCE_WALLET
        and not target_prepaid
    ):
        # From Pay As You Go to a subscription: that plan has to be paid for,
        # so it goes through checkout, which converts this subscription.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "detail": f"Subscribe to {target.name} at checkout to move to it.",
                "code": "checkout_required",
            },
        )

    if provider_billed and queued_prepaid is not None and not target_prepaid:
        # A move to Pay As You Go was queued, which cancelled the paid
        # subscription at period end. Choosing a subscription plan again —
        # the current one or another — puts the subscription back first.
        await _set_provider_cancel_at_period_end(subscription, False)
        subscription.cancel_at_period_end = False
        subscription.canceled_at = None
        subscription.scheduled_plan_id = None
        if undo_scheduled:
            await events.record_event(
                db,
                organization_id=org_id,
                event_type=events.PLAN_CHANGE_SCHEDULED,
                subscription=subscription,
                from_plan_id=previous_plan_id,
                to_plan_id=target.id,
                actor_type=events.ACTOR_USER,
                actor_id=current_user.id,
                payload={"direction": "cancel_scheduled_prepaid", "effective": "immediately"},
            )
            await db.commit()
            await db.refresh(subscription)
            invalidate_entitlements(org_id)
            return await _subscription_response_with_schedule(db, subscription, current_plan)

    if provider_billed and target_prepaid:
        # The period already paid for runs out first. The provider is told to
        # stop at its end; when it reports the subscription over, the row
        # becomes a wallet subscription (``prepaid.convert_if_scheduled``).
        await _set_provider_cancel_at_period_end(subscription, True)
        subscription.cancel_at_period_end = True
        subscription.canceled_at = subscription.canceled_at or datetime.utcnow()
        subscription.scheduled_plan_id = target.id
        await events.record_event(
            db,
            organization_id=org_id,
            event_type=events.PLAN_CHANGE_SCHEDULED,
            subscription=subscription,
            from_plan_id=previous_plan_id,
            to_plan_id=target.id,
            actor_type=events.ACTOR_USER,
            actor_id=current_user.id,
            payload={
                "direction": "to_prepaid",
                "effective": utc_iso(subscription.current_period_end),
            },
        )
        await db.commit()
        await db.refresh(subscription)
        invalidate_entitlements(org_id)
        return await _subscription_response_with_schedule(db, subscription, current_plan)

    if not provider_billed:
        # A trial or a staff comp: no provider to bill, so a plan change is a
        # column change in either direction. (A trial runs on trial limits
        # whichever plan it names, so there is nothing to defer.)
        if not is_upgrade and subscription.source != SOURCE_TRIAL:
            subscription.scheduled_plan_id = target.id
        else:
            subscription.plan_id = target.id
            subscription.scheduled_plan_id = None
    elif subscription.source == SOURCE_POLAR:
        try:
            if undo_scheduled:
                await polar_service.clear_pending_update(subscription)
            else:
                polar_product = polar_service.product_for(target, subscription.billing_period)
                if not polar_product:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"{target.name} is not available for {subscription.billing_period} billing yet.",
                    )
                # Upgrades prorate now; a downgrade is queued at Polar for the
                # next period and applied locally by its subscription.updated.
                await polar_service.change_product(subscription, polar_product, immediately=is_upgrade)
        except polar_service.PolarError as exc:
            raise _polar_http_error(exc)
        if is_upgrade and not undo_scheduled:
            subscription.plan_id = target.id
        subscription.scheduled_plan_id = None if (is_upgrade or undo_scheduled) else target.id
    else:
        stripe_service = await get_stripe_service()
        if is_upgrade and not undo_scheduled:
            if subscription.scheduled_plan_id is not None and current_plan is not None:
                # A queued downgrade already moved Stripe onto the cheaper
                # price. Put the paid-for price back first, so the upgrade's
                # proration credits what the customer actually paid.
                await stripe_service.set_subscription_price(
                    db, subscription, current_plan, proration_behavior="none"
                )
            await stripe_service.update_subscription_plan(
                db=db,
                subscription_id=subscription.id,
                new_plan_id=target.id,
                prorate=True,
            )
            await db.refresh(subscription)
        else:
            # A downgrade, or undoing one: change only what the next invoice
            # charges. The plan the customer already paid for stays until the
            # renewal webhook applies ``scheduled_plan_id``.
            await stripe_service.set_subscription_price(
                db,
                subscription,
                target,
                proration_behavior="none",
            )
        subscription.scheduled_plan_id = None if (is_upgrade or undo_scheduled) else target.id

    if undo_scheduled:
        event_type = events.PLAN_CHANGE_SCHEDULED
    elif subscription.plan_id == target.id:
        event_type = events.PLAN_CHANGED
    else:
        event_type = events.PLAN_CHANGE_SCHEDULED
    applied_now = subscription.plan_id == target.id

    await events.record_event(
        db,
        organization_id=org_id,
        event_type=event_type,
        subscription=subscription,
        from_plan_id=previous_plan_id,
        to_plan_id=target.id,
        actor_type=events.ACTOR_USER,
        actor_id=current_user.id,
        payload={
            "direction": "cancel_scheduled_downgrade"
            if undo_scheduled
            else ("upgrade" if is_upgrade else "downgrade"),
            "effective": "immediately"
            if applied_now
            else utc_iso(subscription.current_period_end),
        },
    )

    await db.commit()
    await db.refresh(subscription)
    invalidate_entitlements(org_id)

    if applied_now and not undo_scheduled and provider_billed:
        try:
            from app.services.email.service import email_service
            from app.core.config import settings

            base = (settings.FRONTEND_URL or "").rstrip("/")
            action_url = f"{base}/dashboard/settings/billing"

            import asyncio
            asyncio.create_task(
                email_service.send_subscription_confirmation(
                    to_email=current_user.email,
                    plan_name=target.name,
                    action_url=action_url,
                )
            )
        except Exception as exc:
            logger.error(f"Failed to send subscription confirmation email on upgrade: {exc}")

    effective_plan = target if applied_now else current_plan
    return await _subscription_response_with_schedule(db, subscription, effective_plan)


async def _set_provider_cancel_at_period_end(subscription: Subscription, cancel: bool) -> None:
    """Tell the provider billing ``subscription`` to stop (or carry on) at the
    end of the paid period."""
    if subscription.source == SOURCE_POLAR:
        try:
            if cancel:
                await polar_service.cancel(subscription, immediate=False)
            else:
                await polar_service.reactivate(subscription)
        except polar_service.PolarError as exc:
            raise _polar_http_error(exc)
        return

    import asyncio
    import stripe

    await get_stripe_service()  # configures the SDK key
    await asyncio.to_thread(
        stripe.Subscription.modify,
        subscription.stripe_subscription_id,
        cancel_at_period_end=cancel,
    )


async def _downgrade_conflicts(
    db: AsyncSession, org_id: uuid.UUID, target: SubscriptionPlan
) -> List[dict]:
    """What the workspace would have to give up to fit ``target``."""
    document = target.entitlements or catalog.entitlements_for_plan(target.slug)
    limits = document.get("limits") or {}
    counts = await get_entitlement_service().usage_snapshot(db, org_id)

    conflicts = []
    for key in catalog.RESOURCE_LIMITS:
        cap = int(limits.get(key, 0))
        if cap == -1:
            continue
        current = counts.get(key, 0)
        if current > cap:
            conflicts.append(
                {
                    "resource": key,
                    "label": catalog.LIMIT_LABELS.get(key, key),
                    "current": current,
                    "allowed": cap,
                }
            )
    return conflicts


@router.post("/subscription/reactivate", response_model=SubscriptionResponse)
async def reactivate_subscription(
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """Undo a pending cancellation, before the paid period runs out."""
    subscription = await _existing_live_subscription(db, org_id)
    if subscription is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No subscription to reactivate"
        )
    if not subscription.cancel_at_period_end:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This subscription is not scheduled to cancel",
        )

    if subscription.source == SOURCE_POLAR and subscription.polar_subscription_id:
        try:
            await polar_service.reactivate(subscription)
        except polar_service.PolarError as exc:
            raise _polar_http_error(exc)
    elif subscription.stripe_subscription_id:
        import asyncio
        import stripe

        await get_stripe_service()  # configures the SDK key
        await asyncio.to_thread(
            stripe.Subscription.modify,
            subscription.stripe_subscription_id,
            cancel_at_period_end=False,
        )

    subscription.cancel_at_period_end = False
    subscription.canceled_at = None
    # The cancellation may have been a queued move to Pay As You Go; keeping
    # the subscription means that move is off.
    if await prepaid.scheduled_prepaid_plan(db, subscription) is not None:
        subscription.scheduled_plan_id = None
    await events.record_event(
        db,
        organization_id=org_id,
        event_type=events.REACTIVATED,
        subscription=subscription,
        to_status=subscription.status,
        actor_type=events.ACTOR_USER,
        actor_id=current_user.id,
    )
    await db.commit()
    await db.refresh(subscription)
    invalidate_entitlements(org_id)

    result = await db.execute(
        select(SubscriptionPlan).where(SubscriptionPlan.id == subscription.plan_id)
    )
    return _subscription_response(subscription, result.scalar_one_or_none())


# ==================== Affiliate coupons ====================


class CouponResponse(BaseModel):
    valid: bool
    code: Optional[str] = None
    percent_off: Optional[float] = None
    duration: Optional[str] = None
    duration_in_months: Optional[int] = None
    #: ``yearly`` (annual plans only) | ``all``
    applies_to: Optional[str] = None
    #: e.g. "20% off your first payment"
    description: Optional[str] = None
    #: Why the code can't be used, in words for the customer.
    message: Optional[str] = None


class ApplyCouponRequest(BaseModel):
    code: str = Field(..., max_length=60)
    billing_period: Literal["monthly", "yearly"] = "yearly"


async def _apply_coupon(
    db: AsyncSession,
    code: str,
    org_id: uuid.UUID,
    user: User,
    billing_period: str,
) -> "affiliate_coupons.CouponQuote":
    try:
        return await affiliate_coupons.apply(
            db, code, organization_id=org_id, user_id=user.id, billing_period=billing_period
        )
    except affiliate_coupons.CouponError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.public_message)


@router.get("/coupon", response_model=CouponResponse)
async def check_coupon(
    code: Optional[str] = None,
    billing_period: Literal["monthly", "yearly"] = "yearly",
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """Check a coupon for this workspace without applying it.

    With no ``code``, checks the coupon of the affiliate this workspace was
    referred by, so checkout can prefill it. Returns ``valid: false`` rather
    than an error when there is none.
    """
    if not code:
        code = await affiliate_coupons.suggested_code(db, org_id)
        if not code:
            return CouponResponse(valid=False)
    try:
        quote = await affiliate_coupons.quote(
            db, code, organization_id=org_id, user_id=current_user.id, billing_period=billing_period
        )
    except affiliate_coupons.CouponError as exc:
        return CouponResponse(valid=False, code=code.strip().upper(), message=exc.public_message)
    return CouponResponse(valid=True, **quote.as_dict())


@router.post("/coupon/apply", response_model=CouponResponse)
async def apply_coupon(
    request: ApplyCouponRequest,
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """Apply a coupon ahead of checkout (the onboarding promo box).

    Credits a new workspace to the coupon's affiliate straight away, so the
    referral holds even if the customer starts a free trial first and pays
    later without re-entering the code.
    """
    quote = await _apply_coupon(db, request.code, org_id, current_user, request.billing_period)
    await db.commit()
    return CouponResponse(valid=True, **quote.as_dict())


# ==================== Hosted checkout (Polar) and billing portal ====================


def _safe_return_path(path: Optional[str], default: str) -> str:
    """A same-site path to send the customer back to. Never an absolute URL."""
    if path and path.startswith("/") and not path.startswith("//") and len(path) <= 300:
        return path
    return default


def _frontend_url(path: str) -> str:
    from app.core.config import settings

    return f"{(settings.FRONTEND_URL or '').rstrip('/')}{path}"


class CheckoutSessionRequest(BaseModel):
    """Start a provider-hosted checkout (Polar)."""

    plan_id: uuid.UUID
    billing_period: Literal["monthly", "yearly"] = "monthly"
    #: Where to land after paying, e.g. ``/dashboard``. Same-site paths only.
    return_path: Optional[str] = None
    #: Where Polar's back button goes, e.g. ``/onboarding/billing``.
    cancel_path: Optional[str] = None
    #: An affiliate coupon code. Checked server-side against the plan's period.
    coupon_code: Optional[str] = Field(None, max_length=60)


class CheckoutSessionResponse(BaseModel):
    url: str
    checkout_id: str


class CheckoutStatusResponse(BaseModel):
    #: ``active`` (subscription is live) | ``pending`` (paid, waiting for the
    #: webhook) | ``open`` | ``failed`` | ``expired``
    status: str


class PortalRequest(BaseModel):
    return_path: Optional[str] = None


class PortalResponse(BaseModel):
    url: str


@router.post("/checkout-session", response_model=CheckoutSessionResponse)
async def create_checkout_session(
    request: CheckoutSessionRequest,
    current_user: User = Depends(get_current_active_user),
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """Send the customer to Polar's hosted checkout.

    Nothing is activated here: the subscription is created by Polar's webhook
    once the payment succeeds, and the return page polls
    ``GET /billing/checkout-session/{id}`` until it has. The organization id
    travels as ``external_customer_id`` and in ``metadata``, which is how the
    webhook knows whose subscription it is.
    """
    _require_checkout_provider(providers.POLAR)

    plan = await db.get(SubscriptionPlan, request.plan_id)
    if plan is None or not plan.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plan not found")
    _refuse_prepaid_checkout(plan)
    product_id = polar_service.product_for(plan, request.billing_period)
    if not product_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{plan.name} is not available for {request.billing_period} billing yet.",
        )

    existing = await _existing_live_subscription(db, org_id)
    if existing is not None and _is_provider_billed(existing) and existing.status in (STATUS_ACTIVE, STATUS_PAST_DUE):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This workspace already has an active subscription. "
                "Use change plan to move between plans."
            ),
        )

    next_path = _safe_return_path(request.return_path, "/dashboard")
    from urllib.parse import quote

    # {CHECKOUT_ID} is filled in by Polar, so it must reach Polar unencoded.
    success_url = _frontend_url("/billing/return") + "?checkout_id={CHECKOUT_ID}&next=" + quote(next_path, safe="")
    body = {
        "products": [product_id],
        "external_customer_id": str(org_id),
        "customer_email": current_user.email,
        "success_url": success_url,
        "return_url": _frontend_url(_safe_return_path(request.cancel_path, "/dashboard/settings/billing")),
        # Trials are ours (card-free, once per account); Polar must not add one.
        "allow_trial": False,
        "metadata": {
            "organization_id": str(org_id),
            "plan_id": str(plan.id),
            "billing_period": request.billing_period,
            "user_id": str(current_user.id),
        },
    }
    if current_user.full_name:
        body["customer_name"] = current_user.full_name[:256]

    if request.coupon_code and request.coupon_code.strip():
        quote = await _apply_coupon(db, request.coupon_code, org_id, current_user, request.billing_period)
        try:
            body["discount_id"] = await affiliate_coupons.polar_discount_id(quote.affiliate)
        except polar_service.PolarError as exc:
            raise _polar_http_error(exc)
        body["allow_discount_codes"] = False
        body["metadata"]["coupon_code"] = quote.code
        await db.commit()

    try:
        checkout = await polar_service.get_polar_client().create_checkout(body)
    except polar_service.PolarError as exc:
        raise _polar_http_error(exc)
    if not checkout.get("url") or not checkout.get("id"):
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="The payment provider did not return a checkout link.")
    return CheckoutSessionResponse(url=checkout["url"], checkout_id=checkout["id"])


@router.get("/checkout-session/{checkout_id}", response_model=CheckoutStatusResponse)
async def get_checkout_session_status(
    checkout_id: str,
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """Has the checkout finished turning into a live subscription yet?"""
    live = await _existing_live_subscription(db, org_id)
    if polar_service.is_live_polar(live) and live.status in (STATUS_ACTIVE, STATUS_PAST_DUE):
        return CheckoutStatusResponse(status="active")

    try:
        checkout = await polar_service.get_polar_client().get_checkout(checkout_id)
    except polar_service.PolarError as exc:
        if exc.status_code == 404:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Checkout not found")
        raise _polar_http_error(exc)
    # Only ever describe this workspace's own checkouts.
    if str((checkout.get("metadata") or {}).get("organization_id")) != str(org_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Checkout not found")

    polar_status = checkout.get("status")
    if polar_status in ("succeeded", "confirmed"):
        return CheckoutStatusResponse(status="pending")
    if polar_status in ("failed", "expired", "open"):
        return CheckoutStatusResponse(status=polar_status)
    return CheckoutStatusResponse(status="pending")


@router.post("/portal", response_model=PortalResponse)
async def create_billing_portal(
    request: PortalRequest,
    org_id: uuid.UUID = Depends(get_current_org_id),
    db: AsyncSession = Depends(get_db),
):
    """A link to the provider's billing portal: card, invoices, receipts.

    Goes to the provider this subscription was created on, whichever provider
    new checkouts currently use.
    """
    subscription = await _existing_live_subscription(db, org_id)
    if subscription is None or not _is_provider_billed(subscription):
        result = await db.execute(
            select(Subscription)
            .where(
                Subscription.organization_id == org_id,
                Subscription.source.in_(PROVIDER_SOURCES),
            )
            .order_by(Subscription.created_at.desc())
            .limit(1)
        )
        subscription = result.scalar_one_or_none()
    if subscription is None or not _is_provider_billed(subscription):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This workspace has no payment account yet. Choose a plan first.",
        )

    return_url = _frontend_url(_safe_return_path(request.return_path, "/dashboard/settings/billing"))
    if subscription.source == SOURCE_POLAR:
        try:
            url = await polar_service.portal_url(subscription, return_url)
        except polar_service.PolarError as exc:
            raise _polar_http_error(exc)
        return PortalResponse(url=url)

    if not subscription.stripe_customer_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="This workspace has no payment account yet.")
    import asyncio
    import stripe

    await get_stripe_service()  # configures the SDK key; 503 when Stripe is gone
    try:
        session = await asyncio.to_thread(
            stripe.billing_portal.Session.create,
            customer=subscription.stripe_customer_id,
            return_url=return_url,
        )
    except Exception as exc:
        logger.warning("Stripe billing portal failed for org %s: %s", org_id, exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The billing portal is not available right now. Please try again later.",
        )
    return PortalResponse(url=session.url)


@public_router.post("/webhooks/polar", status_code=status.HTTP_200_OK)
async def polar_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    """Apply a Polar webhook delivery.

    Always processed, whichever provider is active for new checkouts: an
    existing Polar subscription keeps renewing after a switch back to Stripe.
    A non-2xx makes Polar retry (up to 10 times), so a failure here rolls the
    whole delivery back and answers 500.
    """
    body = await request.body()
    try:
        payload = polar_service.verify_webhook(body, request.headers)
    except polar_service.WebhookVerificationError as exc:
        logger.warning("Rejected Polar webhook: %s", exc)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid signature")

    event_id = request.headers.get("webhook-id") or ""
    try:
        outcome = await polar_service.handle_webhook_event(db, event_id, payload)
    except Exception as exc:
        await db.rollback()
        logger.error("Failed to process Polar webhook %s (%s): %s", event_id, payload.get("type"), exc, exc_info=True)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to process webhook")

    for organization_id in outcome.invalidate:
        invalidate_entitlements(organization_id)
    # Wallet follow-ups, now that the delivery has committed: tell the owners,
    # and switch numbers that were waiting on credit back on. None can fail
    # the delivery.
    await wallet_topups.run_followups(db, outcome.wallet_credits)
    for refund in outcome.wallet_refunds:
        await wallet_topups.after_refund(db, refund)
    for organization_id in outcome.prepaid_started:
        await prepaid.announce(db, organization_id)
    for email, plan_name in outcome.confirmations:
        try:
            import asyncio
            from app.services.email.service import email_service

            asyncio.create_task(
                email_service.send_subscription_confirmation(
                    to_email=email,
                    plan_name=plan_name,
                    action_url=_frontend_url("/dashboard/settings/billing"),
                )
            )
        except Exception as exc:  # pragma: no cover - email is best effort
            logger.error(f"Failed to send subscription confirmation email: {exc}")
    return {"status": "success"}
