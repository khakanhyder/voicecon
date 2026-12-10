"""
Emails the platform team sends by hand from the admin console.

Two kinds, one table:

* ``newsletter`` — one message to every user who opted in to newsletters and
  product updates (``User.marketing_opt_in``). Each copy carries a one-click
  unsubscribe link.
* ``direct`` — one message to one user, whatever their newsletter choice: it
  is about their account, the way a support reply is.

A row is the record of what was sent, by whom and to how many; the copies
themselves are not stored.
"""
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

KIND_NEWSLETTER = "newsletter"
KIND_DIRECT = "direct"

#: Written and saved from the console, not sent yet (newsletters only).
#: ``created_at`` is then when it was last saved.
STATUS_DRAFT = "draft"
STATUS_SENDING = "sending"
STATUS_SENT = "sent"
#: Finished, but some copies could not be delivered.
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"


class EmailCampaign(Base):
    __tablename__ = "email_campaigns"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    #: newsletter | direct
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    #: The line inbox lists show after the subject; hidden in the email itself.
    preview: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    #: What the admin wrote: plain text with light formatting (headings,
    #: bullets, links, buttons), see ``templates.FORMATTING_HELP``.
    body: Mapped[str] = mapped_column(Text, nullable=False)
    #: draft | sending | sent | partial | failed
    status: Mapped[str] = mapped_column(String(20), default=STATUS_SENDING, nullable=False)

    #: The one recipient of a direct email.
    recipient_user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    #: Their address when it was sent: kept even if the user later changes it.
    recipient_email: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)

    recipient_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    sent_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


Index("idx_email_campaigns_created", EmailCampaign.created_at)
Index("idx_email_campaigns_recipient", EmailCampaign.recipient_user_id)
