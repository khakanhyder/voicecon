"""Newsletters, the subscriber list, and direct emails to one user.

* ``GET  /admin/emails/subscribers`` (+ ``/export``) — who opted in to
  newsletters and product updates.
* ``POST /admin/emails/newsletter`` — send one to every subscriber (or, with
  ``test``, only to the signed-in admin, as a preview).
* ``POST /admin/users/{id}/email`` — email one user directly, about their
  account, whatever their newsletter choice.
* ``GET  /admin/emails/campaigns`` — what was sent, by whom, to how many.
* ``POST /admin/emails/preview`` — the email as it will look, sent nowhere.
* ``/admin/emails/drafts`` — newsletters saved to finish later (list, save,
  update, delete); ``draft_id`` on the newsletter send turns one into the
  sent record.
"""
from __future__ import annotations

import csv
import io
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin import audit, require_platform_admin
from app.database import get_db
from app.models.email_campaign import KIND_DIRECT, KIND_NEWSLETTER, STATUS_DRAFT, EmailCampaign
from app.models.user import User
from app.services.email import newsletter
from app.services.email.service import email_service

from ._common import PageParams, iso, like, paginated, parse_uuid

router = APIRouter()
logger = logging.getLogger(__name__)


class MessageRequest(BaseModel):
    subject: str = Field(..., min_length=1, max_length=200)
    #: Plain text; a blank line starts a new paragraph. Never read as HTML.
    body: str = Field(..., min_length=1, max_length=20000)
    #: The line inbox lists show after the subject. Optional.
    preview: Optional[str] = Field(None, max_length=200)

    @field_validator("preview")
    @classmethod
    def _preview_one_line(cls, value: Optional[str]) -> Optional[str]:
        value = " ".join((value or "").split())
        return value or None

    @field_validator("subject", "body")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Cannot be empty")
        return value

    @field_validator("subject")
    @classmethod
    def _one_line(cls, value: str) -> str:
        # A line break in a subject header is a header-injection attempt.
        if "\n" in value or "\r" in value:
            raise ValueError("The subject must be a single line")
        return value


class PreviewRequest(MessageRequest):
    kind: str = Field(KIND_NEWSLETTER, pattern=f"^({KIND_NEWSLETTER}|{KIND_DIRECT})$")


class NewsletterRequest(MessageRequest):
    #: Send only to the signed-in admin, to check how it looks.
    test: bool = False
    #: The saved draft being sent, if any: it becomes the sent record.
    draft_id: Optional[str] = None


class DraftRequest(BaseModel):
    """A newsletter saved to finish later: nothing has to be filled in yet."""

    subject: str = Field("", max_length=200)
    preview: Optional[str] = Field(None, max_length=200)
    body: str = Field("", max_length=20000)

    @field_validator("subject")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return " ".join(value.split())

    @field_validator("preview")
    @classmethod
    def _preview_one_line(cls, value: Optional[str]) -> Optional[str]:
        value = " ".join((value or "").split())
        return value or None

    @field_validator("body")
    @classmethod
    def _something_written(cls, value: str) -> str:
        return value.strip("\n\r ")


def _subscriber_view(user: User) -> dict:
    return {
        "id": str(user.id),
        "email": user.email,
        "full_name": user.full_name,
        "opted_in_at": iso(user.marketing_opt_in_at),
        "created_at": iso(user.created_at),
    }


def _campaign_view(campaign: EmailCampaign, sender: Optional[str] = None) -> dict:
    return {
        "id": str(campaign.id),
        "kind": campaign.kind,
        "subject": campaign.subject,
        "preview": campaign.preview,
        "body": campaign.body,
        "status": campaign.status,
        "recipient_email": campaign.recipient_email,
        "recipient_user_id": str(campaign.recipient_user_id) if campaign.recipient_user_id else None,
        "recipient_count": campaign.recipient_count,
        "sent_count": campaign.sent_count,
        "failed_count": campaign.failed_count,
        "sent_by": sender,
        "created_at": iso(campaign.created_at),
        "finished_at": iso(campaign.finished_at),
    }


def _subscriber_query(search: Optional[str]):
    query = select(User).where(*newsletter.subscriber_filters())
    if search:
        term = like(search.strip())
        query = query.where(or_(User.email.ilike(term), User.full_name.ilike(term)))
    return query


@router.get("/emails/subscribers")
async def list_subscribers(
    search: Optional[str] = Query(None, max_length=200),
    params: PageParams = Depends(),
    db: AsyncSession = Depends(get_db),
):
    query = _subscriber_query(search)
    total = int(
        (await db.execute(select(func.count()).select_from(query.subquery()))).scalar() or 0
    )
    rows = (
        await db.execute(
            query.order_by(User.marketing_opt_in_at.desc().nulls_last(), User.created_at.desc())
            .offset(params.offset)
            .limit(params.page_size)
        )
    ).scalars().all()
    result = paginated([_subscriber_view(u) for u in rows], total, params)
    result["all_users"] = int(
        (
            await db.execute(
                select(func.count(User.id)).where(
                    User.deleted_at.is_(None), ~User.email.like("%@deleted.invalid")
                )
            )
        ).scalar()
        or 0
    )
    return result


@router.get("/emails/subscribers/export")
async def export_subscribers(
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin=Depends(require_platform_admin),
):
    """Every current subscriber as CSV: email, name, when they opted in."""
    rows = (
        await db.execute(_subscriber_query(None).order_by(User.created_at))
    ).scalars().all()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["email", "name", "opted_in_at", "signed_up_at"])
    for user in rows:
        writer.writerow(
            [
                user.email,
                _csv_safe(user.full_name or ""),
                iso(user.marketing_opt_in_at) or "",
                iso(user.created_at) or "",
            ]
        )
    audit(
        db, admin, "newsletter.export", target_type="newsletter",
        summary=f"Exported {len(rows)} newsletter subscribers", request=request,
    )
    await db.commit()
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="newsletter-subscribers.csv"'},
    )


def _csv_safe(value: str) -> str:
    """Stop a name like ``=HYPERLINK(...)`` running as a spreadsheet formula."""
    return f"'{value}" if value[:1] in ("=", "+", "-", "@") else value


@router.get("/emails/campaigns")
async def list_campaigns(
    kind: Optional[str] = Query(None, pattern=f"^({KIND_NEWSLETTER}|{KIND_DIRECT})$"),
    user_id: Optional[str] = Query(None),
    params: PageParams = Depends(),
    db: AsyncSession = Depends(get_db),
):
    # Drafts have their own list: this one is what was sent.
    filters = [EmailCampaign.status != STATUS_DRAFT]
    if kind:
        filters.append(EmailCampaign.kind == kind)
    if user_id:
        filters.append(EmailCampaign.recipient_user_id == parse_uuid(user_id, "user"))
    total = int(
        (await db.execute(select(func.count(EmailCampaign.id)).where(*filters))).scalar() or 0
    )
    rows = (
        await db.execute(
            select(EmailCampaign, User.email)
            .outerjoin(User, User.id == EmailCampaign.created_by)
            .where(*filters)
            .order_by(EmailCampaign.created_at.desc())
            .offset(params.offset)
            .limit(params.page_size)
        )
    ).all()
    return paginated([_campaign_view(c, sender) for c, sender in rows], total, params)


@router.post("/emails/newsletter")
async def send_newsletter(
    payload: NewsletterRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin=Depends(require_platform_admin),
):
    if payload.test:
        message = newsletter.build_newsletter(
            admin, f"[Test] {payload.subject}", payload.body, payload.preview
        )
        if not await email_service.send(message):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The test email could not be sent. Check Email delivery in Settings.",
            )
        return {"test": True, "sent_to": admin.email}

    draft = await _draft(db, payload.draft_id) if payload.draft_id else None
    count = await newsletter.subscriber_count(db)
    if count == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Nobody has opted in to newsletters yet, so there is no one to send it to.",
        )
    campaign = await newsletter.create_newsletter(
        db,
        subject=payload.subject,
        body=payload.body,
        sent_by=admin.id,
        preview=payload.preview,
        draft=draft,
    )
    audit(
        db, admin, "newsletter.send", target_type="email_campaign", target_id=campaign.id,
        summary=f"Sent newsletter \"{payload.subject}\" to {count} subscribers",
        details={"recipients": count}, request=request,
    )
    await db.commit()
    return _campaign_view(campaign, admin.email)


@router.post("/users/{user_id}/email")
async def email_user(
    user_id: str,
    payload: MessageRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    admin=Depends(require_platform_admin),
):
    user = await db.get(User, parse_uuid(user_id, "user"))
    if user is None or user.deleted_at is not None or user.email.endswith("@deleted.invalid"):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown user")
    try:
        campaign = await newsletter.send_direct(
            db,
            user=user,
            subject=payload.subject,
            body=payload.body,
            sent_by=admin.id,
            preview=payload.preview,
        )
    except Exception as exc:  # noqa: BLE001
        logger.error(f"Direct email to user {user.id} failed: {exc}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The email could not be sent. Check Email delivery in Settings.",
        )
    audit(
        db, admin, "user.email", target_type="user", target_id=user.id,
        summary=f"Emailed {user.email}: \"{payload.subject}\"", request=request,
    )
    await db.commit()
    return _campaign_view(campaign, admin.email)


@router.post("/emails/preview")
async def preview_email(payload: PreviewRequest, admin=Depends(require_platform_admin)):
    """Render the email for the signed-in admin's own name, without sending it."""
    build = newsletter.build_newsletter if payload.kind == KIND_NEWSLETTER else newsletter.build_direct
    message = build(admin, payload.subject, payload.body, payload.preview)
    return {"subject": message.subject, "html": message.html, "text": message.text}


# ---------------------------------------------------------------------------
# Drafts
# ---------------------------------------------------------------------------


async def _draft(db: AsyncSession, draft_id: str) -> EmailCampaign:
    draft = await db.get(EmailCampaign, parse_uuid(draft_id, "draft"))
    if draft is None or draft.status != STATUS_DRAFT or draft.kind != KIND_NEWSLETTER:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="This draft no longer exists. It may have been sent or deleted.",
        )
    return draft


def _check_draft(payload: DraftRequest) -> None:
    if not (payload.subject or payload.body or payload.preview):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Write a subject or a message before saving.",
        )


@router.get("/emails/drafts")
async def list_drafts(db: AsyncSession = Depends(get_db)):
    rows = (
        await db.execute(
            select(EmailCampaign, User.email)
            .outerjoin(User, User.id == EmailCampaign.created_by)
            .where(EmailCampaign.status == STATUS_DRAFT, EmailCampaign.kind == KIND_NEWSLETTER)
            .order_by(EmailCampaign.created_at.desc())
            .limit(100)
        )
    ).all()
    return {"items": [_campaign_view(c, saver) for c, saver in rows]}


@router.post("/emails/drafts")
async def create_draft(
    payload: DraftRequest,
    db: AsyncSession = Depends(get_db),
    admin=Depends(require_platform_admin),
):
    _check_draft(payload)
    draft = EmailCampaign(
        kind=KIND_NEWSLETTER,
        status=STATUS_DRAFT,
        subject=payload.subject,
        preview=payload.preview,
        body=payload.body,
        created_by=admin.id,
    )
    db.add(draft)
    await db.commit()
    return _campaign_view(draft, admin.email)


@router.put("/emails/drafts/{draft_id}")
async def update_draft(
    draft_id: str,
    payload: DraftRequest,
    db: AsyncSession = Depends(get_db),
    admin=Depends(require_platform_admin),
):
    _check_draft(payload)
    draft = await _draft(db, draft_id)
    draft.subject = payload.subject
    draft.preview = payload.preview
    draft.body = payload.body
    # For a draft, created_at is when it was last saved, and by whom.
    draft.created_at = datetime.utcnow()
    draft.created_by = admin.id
    await db.commit()
    return _campaign_view(draft, admin.email)


@router.delete("/emails/drafts/{draft_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_draft(draft_id: str, db: AsyncSession = Depends(get_db)):
    draft = await _draft(db, draft_id)
    await db.delete(draft)
    await db.commit()
