"""Free trial credit, card fingerprints, newsletter opt-in, admin email log

Revision ID: 0042_trial_credit_newsletter
Revises: 0041_pricing_review
Create Date: 2026-12-10

* ``wallets.card_fingerprint`` — one card earns one free trial credit.
* ``users.marketing_opt_in`` (+ when it was given or withdrawn) — newsletters
  go only to users who opted in. Everyone starts opted out.
* ``email_campaigns`` — newsletters and direct emails sent from /admin.
* Data: every workspace on a free trial right now (``trialing`` or ``grace``)
  gets the free trial credit, $5, in its wallet. From now on a trial pays for
  its calls from the wallet, and must save a card before its next call. The
  grant uses the same idempotency key as a new trial's grant, so it can never
  be given twice.
"""
import json
import uuid
from datetime import datetime

from alembic import op
import sqlalchemy as sa


revision = "0042_trial_credit_newsletter"
down_revision = "0041_pricing_review"
branch_labels = None
depends_on = None

#: The free trial credit at the time of this release (settings.TRIAL_FREE_CREDITS
#: is $5; platform overrides are not readable from a migration).
FREE_CREDIT_CENTS = 500
KEY_PREFIX = "free_credit:trial:"


def _tables(bind) -> set:
    return set(sa.inspect(bind).get_table_names())


def _columns(bind, table: str) -> set:
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)

    if "wallets" in tables and "card_fingerprint" not in _columns(bind, "wallets"):
        op.add_column("wallets", sa.Column("card_fingerprint", sa.String(64), nullable=True))
        op.create_index("ix_wallets_card_fingerprint", "wallets", ["card_fingerprint"])

    if "users" in tables:
        existing = _columns(bind, "users")
        if "marketing_opt_in" not in existing:
            op.add_column(
                "users",
                sa.Column("marketing_opt_in", sa.Boolean(), nullable=False, server_default="false"),
            )
        if "marketing_opt_in_at" not in existing:
            op.add_column("users", sa.Column("marketing_opt_in_at", sa.DateTime(), nullable=True))
        if "marketing_opt_out_at" not in existing:
            op.add_column("users", sa.Column("marketing_opt_out_at", sa.DateTime(), nullable=True))

    if "email_campaigns" not in tables:
        op.create_table(
            "email_campaigns",
            sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
            sa.Column("kind", sa.String(20), nullable=False),
            sa.Column("subject", sa.String(200), nullable=False),
            sa.Column("preview", sa.String(200), nullable=True),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="sending"),
            sa.Column(
                "recipient_user_id",
                sa.Uuid(as_uuid=True),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("recipient_email", sa.String(255), nullable=True),
            sa.Column("recipient_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("sent_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column(
                "created_by",
                sa.Uuid(as_uuid=True),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
        )
        op.create_index("idx_email_campaigns_created", "email_campaigns", ["created_at"])
        op.create_index("idx_email_campaigns_recipient", "email_campaigns", ["recipient_user_id"])

    if {"subscriptions", "wallets", "wallet_transactions"} <= tables:
        _grant_existing_trials(bind)


def _grant_existing_trials(bind) -> None:
    now = datetime.utcnow()
    org_ids = [
        row[0]
        for row in bind.execute(
            sa.text(
                "SELECT DISTINCT organization_id FROM subscriptions "
                "WHERE status IN ('trialing', 'grace')"
            )
        ).fetchall()
    ]
    for org_id in org_ids:
        key = f"{KEY_PREFIX}{org_id}"
        if bind.execute(
            sa.text("SELECT 1 FROM wallet_transactions WHERE idempotency_key = :key"),
            {"key": key},
        ).first():
            continue

        wallet = bind.execute(
            sa.text(
                "SELECT id, balance_cents, currency FROM wallets "
                "WHERE organization_id = CAST(:org AS uuid) FOR UPDATE"
            ),
            {"org": str(org_id)},
        ).first()
        if wallet is None:
            wallet_id = str(uuid.uuid4())
            bind.execute(
                sa.text(
                    "INSERT INTO wallets (id, organization_id, balance_cents, currency, "
                    "auto_recharge_enabled, auto_recharge_failures, notice_level, created_at, updated_at) "
                    "VALUES (CAST(:id AS uuid), CAST(:org AS uuid), 0, 'usd', false, 0, 'none', :now, :now)"
                ),
                {"id": wallet_id, "org": str(org_id), "now": now},
            )
            balance, currency = 0, "usd"
        else:
            wallet_id, balance, currency = str(wallet.id), int(wallet.balance_cents or 0), wallet.currency or "usd"

        after = balance + FREE_CREDIT_CENTS
        bind.execute(
            sa.text("UPDATE wallets SET balance_cents = :after, notice_level = 'none', updated_at = :now WHERE id = CAST(:id AS uuid)"),
            {"after": after, "now": now, "id": wallet_id},
        )
        bind.execute(
            sa.text(
                "INSERT INTO wallet_transactions (id, wallet_id, organization_id, type, amount_cents, "
                "balance_after_cents, currency, description, idempotency_key, actor_type, details, created_at) "
                "VALUES (CAST(:id AS uuid), CAST(:wallet AS uuid), CAST(:org AS uuid), 'free_credit', :amount, "
                ":after, :currency, 'Free trial credit', :key, 'system', CAST(:details AS JSON), :now)"
            ),
            {
                "id": str(uuid.uuid4()),
                "wallet": wallet_id,
                "org": str(org_id),
                "amount": FREE_CREDIT_CENTS,
                "after": after,
                "currency": currency,
                "key": key,
                "details": json.dumps({"reason": "existing_trial", "migration": revision}),
                "now": now,
            },
        )


def downgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)

    if {"wallets", "wallet_transactions"} <= tables:
        # Undo every free-credit movement (grants and forfeits) so the
        # balance still equals the sum of the ledger once the rows are gone.
        rows = bind.execute(
            sa.text(
                "SELECT id, wallet_id, amount_cents FROM wallet_transactions "
                "WHERE type = 'free_credit'"
            )
        ).fetchall()
        for row in rows:
            bind.execute(
                sa.text(
                    "UPDATE wallets SET balance_cents = balance_cents - :amount "
                    "WHERE id = CAST(:id AS uuid)"
                ),
                {"amount": int(row.amount_cents), "id": str(row.wallet_id)},
            )
        bind.execute(
            sa.text("DELETE FROM wallet_transactions WHERE type = 'free_credit'")
        )

    if "email_campaigns" in tables:
        op.drop_index("idx_email_campaigns_recipient", table_name="email_campaigns")
        op.drop_index("idx_email_campaigns_created", table_name="email_campaigns")
        op.drop_table("email_campaigns")

    if "users" in tables:
        existing = _columns(bind, "users")
        for column in ("marketing_opt_out_at", "marketing_opt_in_at", "marketing_opt_in"):
            if column in existing:
                op.drop_column("users", column)

    if "wallets" in tables and "card_fingerprint" in _columns(bind, "wallets"):
        op.drop_index("ix_wallets_card_fingerprint", table_name="wallets")
        op.drop_column("wallets", "card_fingerprint")
