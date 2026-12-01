"""The admin overview for a chosen period: last 30 days, last month, all time…

Read-only, and separate from ``/overview`` on purpose: that endpoint keeps
serving the "right now" numbers (MRR, totals, alerts) unchanged, and this one
answers "how much happened between these two moments".

The browser sends the window as two instants (``start``/``end``, ISO 8601;
either may be left out for an open end) plus its IANA time zone. The zone is
only used to draw the charts: a call at 02:00 in Karachi belongs to that
Karachi day, not to the previous UTC one.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import extract, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin import require_platform_admin
from app.database import get_db
from app.models.agent import Agent
from app.models.call import Call, PhoneNumber
from app.models.subscription import PaymentFailure
from app.models.user import Organization, User

from ._common import iso, utcnow
from .overview import _as_date
from .revenue import _window, revenue_between

router = APIRouter()

#: Failed call statuses — the same set the "Failed calls (24h)" card counts.
FAILED_CALL_STATUSES = ("failed", "busy", "no-answer", "no_answer", "error")

#: Windows up to this long are charted per day, longer ones per month.
DAILY_UP_TO_DAYS = 92


def _instant(raw: Optional[str], what: str) -> Optional[datetime]:
    """An ISO instant as naive UTC (how the database stores time)."""
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=422, detail=f"{what} must be a date and time, e.g. 2026-11-01T00:00:00Z.")
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _zone(name: Optional[str]) -> ZoneInfo:
    try:
        return ZoneInfo((name or "UTC").strip() or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(status_code=422, detail="Unknown time zone.")


async def _count(db: AsyncSession, column, *conditions) -> int:
    return int((await db.execute(select(func.count(column)).where(*conditions))).scalar() or 0)


async def _hourly(db: AsyncSession, column, conditions: list, extra=None) -> List[Tuple[datetime, int, float]]:
    """Rows bucketed by UTC hour: (hour start, count, sum of ``extra``).

    Grouping by hour keeps the result small whatever the window (24 rows a
    day at most) while still letting the caller regroup by local day.
    """
    day_col = func.date(column)
    hour_col = extract("hour", column)
    select_cols = [day_col, hour_col, func.count()]
    if extra is not None:
        select_cols.append(func.coalesce(func.sum(extra), 0))
    rows = (await db.execute(select(*select_cols).where(*conditions).group_by(day_col, hour_col))).all()
    out = []
    for row in rows:
        start = datetime.combine(_as_date(row[0]), time(int(row[1] or 0)))
        out.append((start, int(row[2] or 0), float(row[3] or 0) if extra is not None else 0.0))
    return out


def _bucket_key(utc_moment: datetime, tz: ZoneInfo, monthly: bool) -> date:
    local = utc_moment.replace(tzinfo=timezone.utc).astimezone(tz).date()
    return local.replace(day=1) if monthly else local


def _buckets(first: date, last: date, monthly: bool) -> List[date]:
    out = []
    current = first.replace(day=1) if monthly else first
    while current <= last:
        out.append(current)
        if monthly:
            current = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
        else:
            current += timedelta(days=1)
    return out


@router.get("/overview/period")
async def overview_period(
    start: Optional[str] = Query(None, max_length=40),
    end: Optional[str] = Query(None, max_length=40),
    tz: Optional[str] = Query(None, max_length=64),
    db: AsyncSession = Depends(get_db),
    _admin=Depends(require_platform_admin),
):
    """Activity and money in ``[start, end)``. No ``start`` means all time."""
    zone = _zone(tz)
    now = utcnow()
    since = _instant(start, "Start")
    until = _instant(end, "End")
    if until is None or until > now:
        until = now
    if since is not None and since >= until:
        raise HTTPException(status_code=422, detail="The start must be before the end.")

    def window(column):
        return _window(column, since, until)

    failed = Call.status.in_(FAILED_CALL_STATUSES)
    seconds = int(
        (
            await db.execute(select(func.coalesce(func.sum(Call.duration_seconds), 0)).where(*window(Call.created_at)))
        ).scalar()
        or 0
    )
    kpis: Dict[str, Any] = {
        "new_organizations": await _count(db, Organization.id, *window(Organization.created_at)),
        "new_users": await _count(db, User.id, *window(User.created_at)),
        "calls": await _count(db, Call.id, *window(Call.created_at)),
        "minutes": round(seconds / 60, 1),
        "failed_calls": await _count(db, Call.id, failed, *window(Call.created_at)),
        "agents_created": await _count(db, Agent.id, *window(Agent.created_at)),
        "numbers_added": await _count(db, PhoneNumber.id, *window(PhoneNumber.created_at)),
        "payment_failures": await _count(db, PaymentFailure.id, *window(PaymentFailure.created_at)),
    }

    revenue = await revenue_between(db, since=since, until=until)

    # Charts. "All time" starts at the first sign-up or call on record.
    first = since
    if first is None:
        earliest = [
            (await db.execute(select(func.min(User.created_at)))).scalar(),
            (await db.execute(select(func.min(Call.created_at)))).scalar(),
        ]
        earliest = [e for e in earliest if e is not None]
        first = min(earliest) if earliest else until
    span_days = (until - first).total_seconds() / 86400
    monthly = span_days > DAILY_UP_TO_DAYS
    first_day = _bucket_key(first, zone, monthly)
    # ``until`` is exclusive: a window ending at local midnight stops the day before.
    last_day = _bucket_key(until - timedelta(microseconds=1), zone, monthly) if until > first else first_day

    calls_by: Dict[date, List[float]] = {}
    for hour_start, count, secs in await _hourly(db, Call.created_at, window(Call.created_at), Call.duration_seconds):
        key = _bucket_key(hour_start, zone, monthly)
        bucket = calls_by.setdefault(key, [0, 0.0])
        bucket[0] += count
        bucket[1] += secs
    users_by: Dict[date, int] = {}
    for hour_start, count, _ in await _hourly(db, User.created_at, window(User.created_at)):
        key = _bucket_key(hour_start, zone, monthly)
        users_by[key] = users_by.get(key, 0) + count

    buckets = _buckets(first_day, last_day, monthly)
    calls_series = [
        {
            "date": b.isoformat(),
            "calls": int(calls_by.get(b, [0, 0])[0]),
            "minutes": round(float(calls_by.get(b, [0, 0.0])[1]) / 60, 1),
        }
        for b in buckets
    ]
    signups_series = [{"date": b.isoformat(), "users": users_by.get(b, 0)} for b in buckets]

    return {
        "start": iso(since),
        "end": iso(until),
        "tz": zone.key,
        "granularity": "month" if monthly else "day",
        "kpis": kpis,
        "revenue": revenue,
        "calls_series": calls_series,
        "signups_series": signups_series,
    }
