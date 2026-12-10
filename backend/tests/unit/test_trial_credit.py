"""
The free trial runs on free credit (2026-12-10).

Before this, a trial had 30 free minutes and needed no card, so anyone with
their own Twilio or Telnyx account could call on our STT/LLM/TTS for free.
Now:

* a new trial gets free credit (``TRIAL_FREE_CREDITS``, $5) in its wallet, and
  each call minute is charged at the Pay As You Go rate;
* no call can start until a card is saved (``TRIAL_CARD_REQUIRED``);
* saving the card switches on automatic charging (at least
  ``AUTO_CHARGE_MINIMUM``, $5), and the first charge moves the workspace to
  Pay As You Go, which ends the trial and its reminder emails;
* a card that already earned free credit on another workspace does not earn
  it again;
* any trial that paid money in is moved to Pay As You Go by the reconciler.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.core.config import settings
from app.core.entitlement_guard import REASON_CARD, EntitlementError, assert_balance
from app.models.subscription import (
    SOURCE_TRIAL,
    SOURCE_WALLET,
    STATUS_ACTIVE,
    STATUS_TRIALING,
    SubscriptionEvent,
)
from app.models.wallet import TXN_FREE_CREDIT
from app.services.billing import catalog, events, wallet as wallet_service, wallet_topups
from app.services.billing import reconciler
from app.services.billing.entitlements import get_entitlement_service, resolve_entitlements, runtime_allows
from app.services.billing.trial import grant_trial
from app.api.v1.endpoints.wallet import _validated_auto_amount
from app.services.billing.wallet import WalletError

from test_payg_wallet import (  # noqa: F401  (db, org, owner, ... are fixtures)
    Obj,
    balance,
    db,
    ledger,
    make_call,
    make_org,
    org,
    org_and_owner,
    owner,
    payg_plan,
    pinned_rate,
    quiet_notices,
    start_trial,
    topup_intent,
)
from app.services.billing.usage_tracker import UsageTracker

pytestmark = [pytest.mark.unit, pytest.mark.billing]



@pytest.fixture(autouse=True)
def quiet_wallet_notices(monkeypatch):
    """Trials draw on the wallet: capture its owner emails instead of sending them."""
    from app.services.billing import wallet_notices

    async def fake_notify(db, organization_id, **kwargs):
        return None

    monkeypatch.setattr(wallet_notices, "notify", fake_notify)

@pytest.fixture(autouse=True)
def trial_settings(monkeypatch):
    monkeypatch.setattr(settings, "TRIAL_FREE_CREDITS", 5, raising=False)
    monkeypatch.setattr(settings, "TRIAL_CARD_REQUIRED", True, raising=False)
    monkeypatch.setattr(settings, "AUTO_CHARGE_MINIMUM", 5, raising=False)


async def granted_trial(db, org, owner):
    subscription = await grant_trial(db, organization_id=org.id, user=owner)
    await db.commit()
    get_entitlement_service().invalidate(org.id)
    return subscription


async def save_card(db, org, *, pm="pm_saved", fingerprint="fp_a", auto=True):
    wallet = await wallet_service.get_wallet(db, org.id, create=True)
    wallet.stripe_payment_method_id = pm
    wallet.stripe_customer_id = "cus_saved"
    wallet.card_fingerprint = fingerprint
    if auto:
        wallet.auto_recharge_enabled = True
        wallet.auto_recharge_threshold_cents = wallet_topups.TRIAL_AUTO_CHARGE_THRESHOLD_CENTS
        wallet.auto_recharge_amount_cents = 500
    await db.commit()
    get_entitlement_service().invalidate(org.id)
    return wallet


@pytest.fixture
def stripe_setup(monkeypatch):
    """A fake Stripe for SetupIntent saves: ``intents`` maps id -> intent."""
    import stripe

    intents = {}

    async def no_stripe():
        return None

    async def card(pm):
        return "visa", "4242", intents.get("__fingerprint__", "fp_a")

    monkeypatch.setattr(wallet_topups, "_configure_stripe", no_stripe)
    monkeypatch.setattr(wallet_topups, "_card_details", card)
    monkeypatch.setattr(wallet_topups, "auto_recharge_supported", lambda: True)
    monkeypatch.setattr(wallet_topups, "schedule_auto_recharge", lambda org_id: None)
    monkeypatch.setattr(stripe.SetupIntent, "retrieve", lambda sid: intents[sid])

    async def no_detach(pm):
        return None

    monkeypatch.setattr(wallet_topups, "detach_card", no_detach)
    return intents


def setup_intent(org, *, sid="seti_1", status="succeeded", pm="pm_new", kind=None):
    return Obj(
        id=sid,
        status=status,
        customer="cus_new",
        payment_method=pm,
        metadata={
            "kind": kind or wallet_topups.CARD_SETUP_KIND,
            "organization_id": str(org.id),
        },
    )


# ---------------------------------------------------------------------------


class TestFreeCredit:
    async def test_a_new_trial_starts_with_five_dollars(self, db, org, owner):
        await granted_trial(db, org, owner)
        rows = await ledger(db, org, TXN_FREE_CREDIT)
        assert [r.amount_cents for r in rows] == [500]
        assert await balance(db, org) == 500

    async def test_the_credit_is_given_once_per_workspace(self, db, org, owner):
        await granted_trial(db, org, owner)
        assert await wallet_service.grant_free_credit(db, org.id) is None
        await db.commit()
        assert await balance(db, org) == 500

    async def test_zero_credits_gives_none(self, db, org, owner, monkeypatch):
        monkeypatch.setattr(settings, "TRIAL_FREE_CREDITS", 0)
        await granted_trial(db, org, owner)
        assert await ledger(db, org) == []

    async def test_a_trial_is_wallet_metered_at_the_payg_rate(self, db, org, owner):
        plan = await payg_plan(db)
        plan.entitlements = {
            **plan.entitlements,
            "billing": {**plan.entitlements["billing"], "per_minute": 0.5},
        }
        await db.commit()
        await granted_trial(db, org, owner)
        ent = await resolve_entitlements(db, org.id, fresh=True)
        assert ent.is_prepaid and ent.is_trial_credit and ent.requires_card
        assert ent.billing["per_minute"] == 0.5
        assert ent.billing["number_monthly_fee"] == 0
        assert ent.limit(catalog.LIMIT_MINUTES) == catalog.UNLIMITED

    async def test_calls_are_charged_from_the_free_credit(self, db, org, owner):
        await granted_trial(db, org, owner)
        call = await make_call(db, org, owner, seconds=150)  # 3 minutes at 35c
        await UsageTracker.record_call_usage(db, call.id, org.id)
        assert await balance(db, org) == 500 - 105
        await db.refresh(call)
        assert float(call.billed_amount) == 1.05

    async def test_payg_is_not_a_trial(self, db, org, owner):
        from test_payg_wallet import put_on_payg

        await put_on_payg(db, org, balance_cents=1000)
        ent = await resolve_entitlements(db, org.id, fresh=True)
        assert ent.is_prepaid and not ent.is_trial_credit and not ent.requires_card


class TestCardRequired:
    async def test_no_call_before_a_card_is_saved(self, db, org, owner):
        await granted_trial(db, org, owner)
        allowed, reason = await runtime_allows(db, org.id, catalog.INBOUND_CALLS)
        assert (allowed, reason) == (False, "card_required")
        ent = await resolve_entitlements(db, org.id)
        with pytest.raises(EntitlementError) as exc:
            await assert_balance(db, ent)
        assert exc.value.payload["reason"] == REASON_CARD

    async def test_with_a_card_the_free_credit_pays(self, db, org, owner):
        await granted_trial(db, org, owner)
        await save_card(db, org)
        assert await runtime_allows(db, org.id, catalog.INBOUND_CALLS) == (True, None)

    async def test_with_a_card_and_no_credit_left_calls_stop(self, db, org, owner):
        await granted_trial(db, org, owner)
        await save_card(db, org, auto=False)
        await wallet_service.apply(
            db, org.id, amount_cents=-500, type="usage", idempotency_key="spent"
        )
        await db.commit()
        allowed, reason = await runtime_allows(db, org.id, catalog.OUTBOUND_CALLS)
        assert (allowed, reason) == (False, "insufficient_balance")

    async def test_the_admin_can_switch_the_card_rule_off(self, db, org, owner, monkeypatch):
        monkeypatch.setattr(settings, "TRIAL_CARD_REQUIRED", False)
        await granted_trial(db, org, owner)
        assert await runtime_allows(db, org.id, catalog.INBOUND_CALLS) == (True, None)


class TestSavingACard:
    async def test_saving_a_card_on_a_trial_turns_on_automatic_charging(
        self, db, org, owner, stripe_setup
    ):
        await granted_trial(db, org, owner)
        stripe_setup["seti_1"] = setup_intent(org)
        outcome = await wallet_topups.finish_card_setup(
            db, organization_id=org.id, setup_intent_id="seti_1"
        )
        assert outcome["saved"] and not outcome["free_credit_forfeited"]
        wallet = await wallet_service.get_wallet(db, org.id)
        assert wallet.stripe_payment_method_id == "pm_new"
        assert (wallet.card_brand, wallet.card_last4, wallet.card_fingerprint) == ("visa", "4242", "fp_a")
        assert wallet.auto_recharge_enabled is True
        assert wallet.auto_recharge_amount_cents == 500
        assert wallet.auto_recharge_threshold_cents == wallet_topups.TRIAL_AUTO_CHARGE_THRESHOLD_CENTS
        # And calls may start.
        assert await runtime_allows(db, org.id, catalog.INBOUND_CALLS) == (True, None)

    async def test_a_bigger_automatic_charge_can_be_chosen(self, db, org, owner, stripe_setup):
        await granted_trial(db, org, owner)
        stripe_setup["seti_1"] = setup_intent(org)
        await wallet_topups.finish_card_setup(
            db, organization_id=org.id, setup_intent_id="seti_1", auto_charge_cents=2500
        )
        wallet = await wallet_service.get_wallet(db, org.id)
        assert wallet.auto_recharge_amount_cents == 2500

    async def test_someone_elses_setup_is_not_found(self, db, org, owner, stripe_setup):
        other, _ = await make_org(db, "Other")
        stripe_setup["seti_1"] = setup_intent(other)
        assert (
            await wallet_topups.finish_card_setup(db, organization_id=org.id, setup_intent_id="seti_1")
            is None
        )

    async def test_an_unfinished_bank_check_saves_nothing(self, db, org, owner, stripe_setup):
        stripe_setup["seti_1"] = setup_intent(org, status="requires_action")
        with pytest.raises(WalletError):
            await wallet_topups.finish_card_setup(db, organization_id=org.id, setup_intent_id="seti_1")
        assert not await wallet_service.has_saved_card(db, org.id)

    async def test_one_card_earns_free_credit_once(self, db, org, owner, stripe_setup):
        # The first workspace used card fp_a for its trial.
        first, first_owner = await make_org(db, "First")
        await granted_trial(db, first, first_owner)
        await save_card(db, first, fingerprint="fp_a")

        # A second account adds the same card: its free credit is taken back.
        await granted_trial(db, org, owner)
        stripe_setup["seti_1"] = setup_intent(org)
        stripe_setup["__fingerprint__"] = "fp_a"
        outcome = await wallet_topups.finish_card_setup(
            db, organization_id=org.id, setup_intent_id="seti_1"
        )
        assert outcome["free_credit_forfeited"] is True
        assert await balance(db, org) == 0
        assert await balance(db, first) == 500

    async def test_forfeit_never_takes_paid_credit(self, db, org, owner):
        await granted_trial(db, org, owner)
        await wallet_service.apply(db, org.id, amount_cents=-400, type="usage", idempotency_key="u1")
        await db.commit()
        movement = await wallet_service.forfeit_free_credit(db, org.id, reason="test")
        await db.commit()
        assert movement.amount_cents == -100
        assert await balance(db, org) == 0


class TestAutomaticCharge:
    async def test_minimum_is_five_dollars(self):
        billing = catalog.billing_config(None)
        with pytest.raises(WalletError):
            _validated_auto_amount(4.99, billing)
        assert _validated_auto_amount(5, billing) == 500

    async def test_used_up_credit_charges_the_card_and_moves_to_payg(
        self, db, org, owner, monkeypatch
    ):
        import stripe

        trial = await granted_trial(db, org, owner)
        wallet = await save_card(db, org)
        wallet.auto_recharge_amount_cents = 300  # below the minimum: raised to $5
        await db.commit()
        await wallet_service.apply(db, org.id, amount_cents=-450, type="usage", idempotency_key="u")
        await db.commit()

        async def no_stripe():
            return None

        charged = []

        def create(**params):
            charged.append(params)
            return topup_intent(org, owner, amount=params["amount"], **params["metadata"])

        monkeypatch.setattr(wallet_topups, "auto_recharge_supported", lambda: True)
        monkeypatch.setattr(wallet_topups, "_configure_stripe", no_stripe)
        monkeypatch.setattr(stripe.PaymentIntent, "create", create)

        result = await wallet_topups.run_auto_recharge(db, org.id)
        assert result.credited and result.activated_plan
        assert charged[0]["amount"] == 500 and charged[0]["off_session"] is True
        assert await balance(db, org) == 50 + 500

        await db.refresh(trial)
        assert trial.source == SOURCE_WALLET and trial.status == STATUS_ACTIVE
        ent = await resolve_entitlements(db, org.id, fresh=True)
        assert ent.is_prepaid and not ent.is_trial_credit


class TestTrialEmails:
    async def test_the_reconciler_moves_a_paid_trial_to_payg(self, db, org, owner):
        trial = await start_trial(db, org, owner)
        # A payment that landed without the trial being converted (before
        # this rule existed): written straight into the ledger.
        await wallet_service.apply(
            db, org.id, amount_cents=1000, type="topup", idempotency_key="old-topup"
        )
        await db.commit()
        await reconciler.reconcile_subscriptions(db)
        await db.refresh(trial)
        assert trial.source == SOURCE_WALLET and trial.status == STATUS_ACTIVE

    async def test_trial_reminders_skip_workspaces_that_paid(self, db, org, owner, monkeypatch):
        trial = await start_trial(db, org, owner)
        trial.trial_end = datetime.utcnow() + timedelta(hours=20)
        await db.commit()
        await wallet_service.apply(
            db, org.id, amount_cents=1000, type="topup", idempotency_key="old-topup"
        )
        await db.commit()

        sent = []

        async def notify(db_, subscription, **kwargs):
            sent.append(kwargs["subject"])

        monkeypatch.setattr(reconciler, "_notify", notify)
        report = reconciler.ReconcileReport()
        await reconciler._send_trial_notices(db, datetime.utcnow(), report)
        assert sent == []

    async def test_unpaid_trials_still_get_their_reminder(self, db, org, owner, monkeypatch):
        trial = await start_trial(db, org, owner)
        trial.trial_end = datetime.utcnow() + timedelta(hours=20)
        await db.commit()
        sent = []

        async def notify(db_, subscription, **kwargs):
            sent.append(kwargs["subject"])

        monkeypatch.setattr(reconciler, "_notify", notify)
        await reconciler._send_trial_notices(db, datetime.utcnow(), reconciler.ReconcileReport())
        assert sent == ["Your free trial ends tomorrow"]
