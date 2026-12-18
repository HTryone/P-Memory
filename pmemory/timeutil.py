from __future__ import annotations

from datetime import datetime, timezone

from pmemory.errors import ValidationError


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("datetime must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def now_iso() -> str:
    return to_iso(now_utc())


def parse_time(value: str, field_name: str = "time") -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field_name} must be a timezone-aware ISO-8601 string.")
    raw = value.strip()
    if raw.endswith("Z") or raw.endswith("z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValidationError(f"{field_name} must be a timezone-aware ISO-8601 string.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValidationError(f"{field_name} must include an explicit timezone offset, for example +08:00 or Z.")
    return parsed.astimezone(timezone.utc)


def normalize_time(value: str | None, field_name: str = "time") -> str | None:
    if value is None:
        return None
    return to_iso(parse_time(value, field_name))
