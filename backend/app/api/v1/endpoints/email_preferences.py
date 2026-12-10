"""
Public newsletter unsubscribe, mounted at ``/email``.

No sign-in: the link in a newsletter carries the user id and a signed token
(``services.email.newsletter.unsubscribe_token``) and can only switch
newsletters *off*. ``POST`` is also what mail apps send for RFC 8058 one-click
unsubscribe (``List-Unsubscribe-Post: List-Unsubscribe=One-Click``), with the
id and token in the query string and a form body we do not need to read.

Answers the same way for a bad link and an unknown user, so a link cannot be
used to find out whether an account exists.
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_db
from app.services.email import newsletter

router = APIRouter()

_BAD_LINK = "This unsubscribe link is not valid. You can turn newsletters off in Settings."


@router.post("/unsubscribe")
async def unsubscribe(
    u: str = Query(..., max_length=64),
    t: str = Query(..., max_length=64),
    db: AsyncSession = Depends(get_db),
):
    try:
        user_id = uuid.UUID(u)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_BAD_LINK)
    user = await newsletter.unsubscribe(db, user_id, t)
    if user is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_BAD_LINK)
    return {"unsubscribed": True}
