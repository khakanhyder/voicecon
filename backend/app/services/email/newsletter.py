"""
Newsletters, product updates and direct emails sent from the admin console.

* **Who gets a newsletter:** only users who opted in (``User.marketing_opt_in``)
  — a box at sign-up, a switch in Settings — and whose account is active.
  Account and billing emails never depend on it.
* **Unsubscribing:** every newsletter carries a signed link (and the RFC 8058
  ``List-Unsubscribe`` headers, so mail apps show their own button). The
  token is an HMAC of the user id under ``SECRET_KEY``: nothing is stored, it
  never expires, and it can only ever switch newsletters *off*.
* **Direct emails** go to one user regardless of that choice: they are about
  the account, like a support reply.

Sending runs in the background in this process: a restart mid-way stops the
rest of a newsletter, and the campaign row then shows how many went out.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import uuid
from datetime import datetime
from typing import Optional
from urllib.parse import urlencode

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.email_campaign import (
    KIND_DIRECT,
    KIND_NEWSLETTER,
    STATUS_FAILED,
    STATUS_PARTIAL,
    STATUS_SENDING,
    STATUS_SENT,
    EmailCampaign,
)
from app.models.user import User
from app.services.email.base import EmailMessage
from app.services.email.templates import render_message_email

logger = logging.getLogger(__name__)

#: How many copies of a newsletter are handed to the mail server at once.
SEND_CONCURRENCY = 4
#: Progress is written to the campaign row every this many copies.
PROGRESS_EVERY = 25

# Fire-and-forget send tasks; held so they are not garbage-collected mid-send.
_tasks: set = set()


# ---------------------------------------------------------------------------
# Opt-in
# ---------------------------------------------------------------------------


def set_opt_in(user: User, value: bool, *, now: Optional[datetime] = None) -> bool:
    """Record the user's newsletter choice. Returns whether it changed. Staged."""
    value = bool(value)
    if bool(user.marketing_opt_in) == value:
        return False
    now = now or datetime.utcnow()
    user.marketing_opt_in = value
    if value:
        user.marketing_opt_in_at = now
    else:
        user.marketing_opt_out_at = now
    return True


def subscriber_filters():
    """Who a newsletter goes to: opted in, active, not deleted."""
    return (
        User.marketing_opt_in.is_(True),
        User.is_active.is_(True),
        User.deleted_at.is_(None),
        User.deactivated_at.is_(None),
        ~User.email.like("%@deleted.invalid"),
    )


async def subscriber_count(db: AsyncSession) -> int:
    return int(
        (await db.execute(select(func.count(User.id)).where(*subscriber_filters()))).scalar() or 0
    )


# ---------------------------------------------------------------------------
# Unsubscribe links
# ---------------------------------------------------------------------------


def unsubscribe_token(user_id: uuid.UUID) -> str:
    digest = hmac.new(
        settings.SECRET_KEY.encode(), f"unsubscribe:{user_id}".encode(), hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(digest[:18]).decode().rstrip("=")


def verify_unsubscribe_token(user_id: uuid.UUID, token: str) -> bool:
    return hmac.compare_digest(unsubscribe_token(user_id), (token or "").strip())


def unsubscribe_page_url(user: User) -> str:
    """The link in the email's footer: a page that confirms it is done."""
    base = (settings.FRONTEND_URL or "").rstrip("/")
    query = urlencode({"u": str(user.id), "t": unsubscribe_token(user.id)})
    return f"{base}/unsubscribe?{query}"


def one_click_url(user: User) -> Optional[str]:
    """The RFC 8058 one-click endpoint mail apps POST to, or ``None`` when the
    API's public address is not configured."""
    base = (settings.API_BASE_URL or "").rstrip("/")
    if not base:
        return None
    query = urlencode({"u": str(user.id), "t": unsubscribe_token(user.id)})
    return f"{base}{settings.API_V1_PREFIX}/email/unsubscribe?{query}"


# ---------------------------------------------------------------------------
# Building and sending
# ---------------------------------------------------------------------------


def _greeting(user: User) -> str:
    first = (user.full_name or "").strip().split(" ")[0] if user.full_name else ""
    return f"Hi {first}," if first else "Hi,"


def build_newsletter(
    user: User, subject: str, body: str, preview: Optional[str] = None
) -> EmailMessage:
    page = unsubscribe_page_url(user)
    html, text = render_message_email(
        brand=settings.APP_NAME,
        body=body,
        greeting=_greeting(user),
        preview=preview,
        footer=(
            f"You are receiving this because you signed up for {settings.APP_NAME} "
            "news and product updates."
        ),
        unsubscribe_url=page,
    )
    one_click = one_click_url(user)
    headers = {"List-Unsubscribe": f"<{one_click or page}>"}
    if one_click:
        headers["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    return EmailMessage(
        to=user.email,
        to_name=user.full_name or None,
        subject=subject,
        html=html,
        text=text,
        headers=headers,
    )


def build_direct(
    user: User, subject: str, body: str, preview: Optional[str] = None
) -> EmailMessage:
    html, text = render_message_email(
        brand=settings.APP_NAME,
        body=body,
        greeting=_greeting(user),
        preview=preview,
        footer=f"Sent to you by the {settings.APP_NAME} team about your account. Reply to this email to answer.",
    )
    return EmailMessage(
        to=user.email,
        to_name=user.full_name or None,
        subject=subject,
        html=html,
        text=text,
    )


async def send_direct(
    db: AsyncSession,
    *,
    user: User,
    subject: str,
    body: str,
    sent_by: Optional[uuid.UUID],
    preview: Optional[str] = None,
) -> EmailCampaign:
    """Email one user now, and log it. Commits. Raises if the mail server refuses."""
    from app.services.email.service import email_service

    campaign = EmailCampaign(
        kind=KIND_DIRECT,
        subject=subject,
        preview=preview or None,
        body=body,
        recipient_user_id=user.id,
        recipient_email=user.email,
        recipient_count=1,
        created_by=sent_by,
    )
    db.add(campaign)
    try:
        await email_service.send(build_direct(user, subject, body, preview), raise_on_error=True)
        campaign.status = STATUS_SENT
        campaign.sent_count = 1
    except Exception:
        campaign.status = STATUS_FAILED
        campaign.failed_count = 1
        campaign.finished_at = datetime.utcnow()
        await db.commit()
        raise
    campaign.finished_at = datetime.utcnow()
    await db.commit()
    return campaign


async def create_newsletter(
    db: AsyncSession,
    *,
    subject: str,
    body: str,
    sent_by: Optional[uuid.UUID],
    preview: Optional[str] = None,
    draft: Optional[EmailCampaign] = None,
) -> EmailCampaign:
    """Log a newsletter and start sending it in the background. Commits.

    ``draft``: a saved draft being sent. It becomes the sent record, so it
    leaves the drafts list.
    """
    campaign = draft or EmailCampaign(kind=KIND_NEWSLETTER)
    campaign.subject = subject
    campaign.preview = preview or None
    campaign.body = body
    campaign.status = STATUS_SENDING
    campaign.recipient_count = await subscriber_count(db)
    campaign.created_by = sent_by
    campaign.created_at = datetime.utcnow()
    if draft is None:
        db.add(campaign)
    await db.commit()
    task = asyncio.get_running_loop().create_task(_send_newsletter_task(campaign.id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return campaign


async def _send_newsletter_task(campaign_id: uuid.UUID) -> None:
    from app.database import get_db_session

    try:
        async with get_db_session() as db:
            await send_newsletter(db, campaign_id)
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Newsletter {campaign_id} stopped: {exc}", exc_info=True)


async def send_newsletter(db: AsyncSession, campaign_id: uuid.UUID) -> EmailCampaign:
    """Send a logged newsletter to everyone subscribed now. Commits progress.

    The audience is read when sending starts, so someone who unsubscribed
    after the admin pressed Send is not emailed.
    """
    from app.services.email.service import email_service

    campaign = await db.get(EmailCampaign, campaign_id)
    if campaign is None:
        raise ValueError(f"Unknown campaign {campaign_id}")
    users = list(
        (await db.execute(select(User).where(*subscriber_filters()).order_by(User.created_at)))
        .scalars()
        .all()
    )
    campaign.recipient_count = len(users)
    await db.commit()

    semaphore = asyncio.Semaphore(SEND_CONCURRENCY)
    sent = failed = 0

    async def deliver(user: User) -> bool:
        async with semaphore:
            message = build_newsletter(user, campaign.subject, campaign.body, campaign.preview)
            return await email_service.send(message)

    for start in range(0, len(users), PROGRESS_EVERY):
        batch = users[start : start + PROGRESS_EVERY]
        results = await asyncio.gather(*(deliver(u) for u in batch), return_exceptions=True)
        for result in results:
            if result is True:
                sent += 1
            else:
                failed += 1
        campaign.sent_count = sent
        campaign.failed_count = failed
        await db.commit()

    campaign.finished_at = datetime.utcnow()
    if failed and not sent:
        campaign.status = STATUS_FAILED
    elif failed:
        campaign.status = STATUS_PARTIAL
    else:
        campaign.status = STATUS_SENT
    await db.commit()
    logger.info(f"Newsletter {campaign.id}: {sent} sent, {failed} failed")
    return campaign


async def unsubscribe(db: AsyncSession, user_id: uuid.UUID, token: str) -> Optional[User]:
    """Turn newsletters off for the user a valid link names. Commits.

    Returns the user, or ``None`` for a link that is not valid.
    """
    if not verify_unsubscribe_token(user_id, token):
        return None
    user = await db.get(User, user_id)
    if user is None:
        return None
    if set_opt_in(user, False):
        await db.commit()
    return user
