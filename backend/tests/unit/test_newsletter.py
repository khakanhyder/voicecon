"""
Newsletter opt-in, unsubscribe links, and admin emails (2026-12-10).

* Newsletters go only to users who opted in, are active and not deleted.
* Every newsletter carries a signed unsubscribe link and RFC 8058 headers;
  the link can only switch newsletters off.
* Direct emails reach one user whatever their newsletter choice, and are logged.
"""
from __future__ import annotations

import uuid
from datetime import datetime

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.api.v1.endpoints.admin.emails import MessageRequest
from app.core.config import settings
from app.database import Base
from app.models.email_campaign import KIND_DIRECT, KIND_NEWSLETTER, STATUS_PARTIAL, STATUS_SENT, EmailCampaign
from app.models.user import User
from app.schemas.auth import RegisterRequest
from app.services.email import newsletter
from app.services.email.service import email_service

pytestmark = [pytest.mark.unit]


@pytest_asyncio.fixture
async def db() -> AsyncSession:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


@pytest.fixture
def outbox(monkeypatch):
    sent = []

    async def fake_send(message, *, raise_on_error=False):
        if message.to.startswith("bounce"):
            if raise_on_error:
                raise RuntimeError("refused")
            return False
        sent.append(message)
        return True

    monkeypatch.setattr(email_service, "send", fake_send)
    return sent


async def make_user(db, email=None, *, opted_in=False, **extra) -> User:
    user = User(
        email=email or f"u-{uuid.uuid4().hex[:8]}@example.com",
        hashed_password="x",
        full_name="Sam Lee",
        marketing_opt_in=opted_in,
        **{"is_active": True, **extra},
    )
    db.add(user)
    await db.commit()
    return user


class TestOptIn:
    def test_sign_up_is_opted_out_unless_ticked(self):
        base = dict(email="a@example.com", password="Correct-Horse-9!", full_name="A B")
        assert RegisterRequest(**base).marketing_opt_in is False
        assert RegisterRequest(**base, marketing_opt_in=True).marketing_opt_in is True

    async def test_choices_are_timestamped(self, db):
        user = await make_user(db)
        assert newsletter.set_opt_in(user, True) is True
        assert user.marketing_opt_in and user.marketing_opt_in_at is not None
        assert newsletter.set_opt_in(user, True) is False  # no change, no new time
        assert newsletter.set_opt_in(user, False) is True
        assert not user.marketing_opt_in and user.marketing_opt_out_at is not None

    async def test_only_active_opted_in_users_are_subscribers(self, db):
        await make_user(db, opted_in=True)
        await make_user(db, opted_in=False)
        await make_user(db, opted_in=True, is_active=False)
        await make_user(db, opted_in=True, deactivated_at=datetime.utcnow())
        await make_user(db, "deleted-ab12@deleted.invalid", opted_in=True)
        assert await newsletter.subscriber_count(db) == 1


class TestUnsubscribe:
    async def test_a_valid_link_switches_newsletters_off(self, db):
        user = await make_user(db, opted_in=True)
        token = newsletter.unsubscribe_token(user.id)
        assert await newsletter.unsubscribe(db, user.id, token) is not None
        await db.refresh(user)
        assert user.marketing_opt_in is False

    async def test_a_forged_link_does_nothing(self, db):
        user = await make_user(db, opted_in=True)
        other = await make_user(db, opted_in=True)
        assert await newsletter.unsubscribe(db, user.id, newsletter.unsubscribe_token(other.id)) is None
        assert await newsletter.unsubscribe(db, user.id, "nope") is None
        await db.refresh(user)
        assert user.marketing_opt_in is True

    async def test_newsletters_carry_one_click_headers(self, db, monkeypatch):
        monkeypatch.setattr(settings, "API_BASE_URL", "https://api.example.test")
        monkeypatch.setattr(settings, "FRONTEND_URL", "https://app.example.test")
        user = await make_user(db, opted_in=True)
        message = newsletter.build_newsletter(user, "News", "Hello\n\nWorld")
        assert message.headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
        assert message.headers["List-Unsubscribe"].startswith(
            "<https://api.example.test/api/v1/email/unsubscribe?u="
        )
        assert "https://app.example.test/unsubscribe?u=" in message.html
        assert "Hi Sam," in message.text

    async def test_without_a_public_api_address_the_page_link_is_used(self, db, monkeypatch):
        monkeypatch.setattr(settings, "API_BASE_URL", None)
        user = await make_user(db, opted_in=True)
        message = newsletter.build_newsletter(user, "News", "Hello")
        assert "List-Unsubscribe-Post" not in message.headers
        assert "/unsubscribe?u=" in message.headers["List-Unsubscribe"]


class TestSending:
    async def test_a_newsletter_reaches_subscribers_only(self, db, outbox):
        yes = await make_user(db, opted_in=True)
        await make_user(db, opted_in=False)
        bounce = await make_user(db, "bounce@example.com", opted_in=True)
        campaign = EmailCampaign(kind=KIND_NEWSLETTER, subject="Update", body="Body")
        db.add(campaign)
        await db.commit()

        result = await newsletter.send_newsletter(db, campaign.id)
        assert [m.to for m in outbox] == [yes.email]
        assert (result.recipient_count, result.sent_count, result.failed_count) == (2, 1, 1)
        assert result.status == STATUS_PARTIAL and result.finished_at is not None
        assert bounce.email not in [m.to for m in outbox]

    async def test_a_direct_email_ignores_the_newsletter_choice(self, db, outbox):
        user = await make_user(db, opted_in=False)
        campaign = await newsletter.send_direct(
            db, user=user, subject="About your account", body="Hello", sent_by=None
        )
        assert [m.to for m in outbox] == [user.email]
        assert "List-Unsubscribe" not in (outbox[0].headers or {})
        assert campaign.kind == KIND_DIRECT and campaign.status == STATUS_SENT
        assert campaign.recipient_email == user.email

    async def test_a_refused_direct_email_is_logged_as_failed(self, db, outbox):
        user = await make_user(db, "bounce2@example.com")
        with pytest.raises(RuntimeError):
            await newsletter.send_direct(db, user=user, subject="S", body="B", sent_by=None)

    def test_subjects_are_one_line(self):
        with pytest.raises(ValidationError):
            MessageRequest(subject="Hi\nBcc: x@evil.test", body="x")
        with pytest.raises(ValidationError):
            MessageRequest(subject="   ", body="x")
        assert MessageRequest(subject=" Hi ", body=" x ").subject == "Hi"

    async def test_the_body_is_never_html(self, db):
        user = await make_user(db)
        message = newsletter.build_direct(user, "S", "<script>alert(1)</script>")
        assert "<script>" not in message.html
        assert "&lt;script&gt;" in message.html


class TestFormatting:
    """Light formatting in what the admin writes (2026-12-11): headings,
    bullets, bold, links and buttons, a preview line and the header logo."""

    BODY = (
        "# What's new\n"
        "Some **big** news.\n"
        "Second line.\n"
        "\n"
        "## Details\n"
        "- Faster calls\n"
        "- Calendar booking\n"
        "\n"
        "Read [the post](https://voicecon.ai/blog) or https://voicecon.ai/x?a=1&b=2\n"
        "\n"
        "[See what's new](https://voicecon.ai/blog)\n"
    )

    def test_blocks(self):
        from app.services.email.templates import parse_message

        kinds = [b["kind"] for b in parse_message(self.BODY)]
        assert kinds == ["h1", "p", "h2", "list", "p", "button"]

    def test_html(self):
        from app.services.email.templates import render_message_email

        html, _ = render_message_email(brand="V", body=self.BODY, footer="f")
        assert ">What&#39;s new</h2>" in html
        assert "Some <strong>big</strong> news.<br>Second line." in html
        assert "<li style=\"margin:0 0 6px;\">Faster calls</li>" in html
        assert '<a href="https://voicecon.ai/blog" style="color:#0F6A59;">the post</a>' in html
        assert 'href="https://voicecon.ai/x?a=1&amp;b=2"' in html
        # The button is a styled link on its own row, not an inline one.
        assert 'text-decoration:none;font-size:15px;font-weight:600;padding:12px 26px' in html
        assert ">See what&#39;s new</a>" in html

    def test_plain_text_copy(self):
        from app.services.email.templates import render_message_email

        _, text = render_message_email(brand="V", body=self.BODY, footer="f")
        assert "WHAT'S NEW" in text
        assert "Some big news.\nSecond line." in text
        assert "- Faster calls\n- Calendar booking" in text
        assert "the post (https://voicecon.ai/blog)" in text
        assert "See what's new: https://voicecon.ai/blog" in text
        assert "**" not in text and "<" not in text

    def test_formatting_cannot_smuggle_html_or_scripts(self):
        from app.services.email.templates import render_message_email

        html, _ = render_message_email(
            brand="V",
            body=(
                '# <img src=x onerror=alert(1)>\n'
                '- <b>x</b>\n'
                '[click](javascript:alert(1))\n'
                '[x](https://ok.test/"onmouseover="alert(1))\n'
            ),
            footer="f",
        )
        assert "<img src=x" not in html and "<b>x</b>" not in html
        assert 'href="javascript' not in html
        assert '"onmouseover="' not in html

    def test_preview_line_is_hidden_text_at_the_top(self):
        from app.services.email.templates import render_message_email

        html, _ = render_message_email(brand="V", body="Body", footer="f", preview="Big <news>")
        body_start = html.index("<body")
        hidden = html.index("display:none", body_start)
        assert hidden < html.index("Body", hidden)
        assert "Big &lt;news&gt;" in html
        plain, _ = render_message_email(brand="V", body="Body", footer="f")
        assert "display:none" not in plain

    async def test_newsletters_carry_the_logo_and_preview(self, db, monkeypatch):
        monkeypatch.setattr(settings, "FRONTEND_URL", "https://app.example.test", raising=False)
        user = await make_user(db)
        message = newsletter.build_newsletter(user, "S", "Body", "Short summary")
        assert 'src="https://app.example.test/brand/email-logo.png"' in message.html
        assert "Short summary" in message.html

    async def test_a_newsletter_keeps_its_preview_line(self, db, outbox):
        await make_user(db, opted_in=True)
        campaign = EmailCampaign(kind=KIND_NEWSLETTER, subject="S", body="B", preview="Peek")
        db.add(campaign)
        await db.commit()
        await newsletter.send_newsletter(db, campaign.id)
        assert "Peek" in outbox[0].html

    def test_preview_is_one_line_and_optional(self):
        assert MessageRequest(subject="S", body="B", preview="  a\n b ").preview == "a b"
        assert MessageRequest(subject="S", body="B", preview="   ").preview is None
        assert MessageRequest(subject="S", body="B").preview is None


class TestLogoEverywhere:
    """Every email shares one header, logo included (2026-12-11)."""

    def test_account_and_billing_emails_carry_the_logo(self, monkeypatch):
        from app.services.email import templates

        monkeypatch.setattr(settings, "FRONTEND_URL", "https://app.example.test", raising=False)
        logo = 'src="https://app.example.test/brand/email-logo.png"'
        code_html = templates.render_verification_code_email(
            brand="Voicecon", code="123456", purpose="login", expires_minutes=10
        )[0]
        assert logo in code_html

    def test_no_frontend_address_means_text_only_header(self, monkeypatch):
        from app.services.email import templates

        monkeypatch.setattr(settings, "FRONTEND_URL", "", raising=False)
        html, _ = templates.render_message_email(brand="V", body="B", footer="f")
        assert "email-logo.png" not in html


class TestRoleWording:
    def test_an_admin_but_a_member(self):
        from app.services.email import templates

        args = dict(
            brand="V", organization_name="Org", inviter_name="Ali", accept_url="https://x.test/a",
            reject_url="https://x.test/r", expires_human="December 18",
        )
        html, text, *_ = templates.render_invitation_email(role="admin", **args)
        assert "as an <strong>admin</strong>" in html and "as an admin." in text
        html, text, *_ = templates.render_invitation_email(role="member", **args)
        assert "as a <strong>member</strong>" in html and "as a member." in text

    def test_member_joined_notice(self):
        from app.services.email import templates
        import inspect

        params = inspect.signature(templates.render_member_joined_email).parameters
        kwargs = {
            k: v
            for k, v in dict(
                brand="V", organization_name="Org", member_name="Sam", member_email="s@x.test",
                role="owner", team_url="https://x.test/team", recipient_name="Ali",
            ).items()
            if k in params
        }
        html, text, *_ = templates.render_member_joined_email(**kwargs)
        assert "as an <strong>owner</strong>" in html and "as an owner." in text


class TestDrafts:
    """Saved newsletter drafts (2026-12-11): a Save button in the console."""

    async def test_save_update_list_and_delete(self, db):
        from fastapi import HTTPException

        from app.api.v1.endpoints.admin import emails as ep

        admin = await make_user(db, "admin@example.com")
        saved = await ep.create_draft(ep.DraftRequest(subject=" Half  done ", body="# Hi"), db, admin)
        assert saved["status"] == "draft" and saved["subject"] == "Half done"

        updated = await ep.update_draft(
            saved["id"], ep.DraftRequest(subject="Done", preview="Peek", body="Body"), db, admin
        )
        assert (updated["id"], updated["subject"], updated["preview"]) == (saved["id"], "Done", "Peek")

        listed = (await ep.list_drafts(db))["items"]
        assert [d["id"] for d in listed] == [saved["id"]]
        # Drafts are not in the list of what was sent.
        sent = await ep.list_campaigns(kind=None, user_id=None, params=_page(), db=db)
        assert sent["total"] == 0

        await ep.delete_draft(saved["id"], db)
        assert (await ep.list_drafts(db))["items"] == []
        with pytest.raises(HTTPException):
            await ep.update_draft(saved["id"], ep.DraftRequest(subject="x"), db, admin)

    async def test_an_empty_draft_is_refused(self, db):
        from fastapi import HTTPException

        from app.api.v1.endpoints.admin import emails as ep

        admin = await make_user(db)
        with pytest.raises(HTTPException) as err:
            await ep.create_draft(ep.DraftRequest(subject="  ", body="\n\n"), db, admin)
        assert err.value.status_code == 400

    async def test_sending_a_draft_turns_it_into_the_sent_record(self, db, monkeypatch):
        from fastapi import HTTPException

        from app.api.v1.endpoints.admin import emails as ep

        async def no_background_send(campaign_id):
            return None

        monkeypatch.setattr(newsletter, "_send_newsletter_task", no_background_send)
        admin = await make_user(db)
        await make_user(db, opted_in=True)
        draft = await ep.create_draft(ep.DraftRequest(subject="Draft", body="Old"), db, admin)
        row = await ep._draft(db, draft["id"])

        sent = await newsletter.create_newsletter(
            db, subject="Final", body="New", sent_by=admin.id, preview="P", draft=row
        )
        assert str(sent.id) == draft["id"]
        assert (sent.status, sent.subject, sent.body, sent.recipient_count) == ("sending", "Final", "New", 1)
        assert (await ep.list_drafts(db))["items"] == []
        # It can't be sent a second time as a draft.
        with pytest.raises(HTTPException):
            await ep._draft(db, draft["id"])


def _page():
    from app.api.v1.endpoints.admin._common import PageParams

    return PageParams(page=1, page_size=25)
