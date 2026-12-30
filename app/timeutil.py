"""时间工具。数据库里的时刻一律存 UTC；SQLite 读回来是不带时区的值，按 UTC 解释。"""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

CN = ZoneInfo("Asia/Shanghai")
UTC = timezone.utc


def now_utc() -> datetime:
    return datetime.now(UTC)


def to_cn(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(CN)


def today_cn() -> date:
    return now_utc().astimezone(CN).date()


def iso_cn(dt: datetime | None) -> str | None:
    return to_cn(dt).isoformat(timespec="seconds") if dt else None


def iso_date(d: date | None) -> str | None:
    return d.isoformat() if d else None


def fmt_cn(dt: datetime | None, pattern: str = "%m-%d %H:%M") -> str:
    return to_cn(dt).strftime(pattern) if dt else "—"
