from __future__ import annotations

import hashlib
import ntpath
import posixpath
import re
import unicodedata
from collections.abc import Iterable
from urllib.parse import quote, unquote


_WINDOWS_ABSOLUTE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|//)")
_DOMAIN_FRAGMENT = re.compile(r"[^a-z0-9_-]+")
_DOMAIN_ID = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")


def normalize_workspace_path(raw: str | None) -> dict[str, str | bool]:
    text = unicodedata.normalize("NFKC", str(raw or "")).strip().strip("\"'")
    if not text:
        raise ValueError("workspace path is empty")
    is_windows = bool(_WINDOWS_ABSOLUTE.match(text))
    if is_windows:
        normalized = ntpath.normpath(text)
        drive, _tail = ntpath.splitdrive(normalized)
        if not drive or not (normalized.startswith("\\\\") or normalized[len(drive):len(drive) + 1] in {"\\", "/"}):
            raise ValueError("workspace path must be absolute")
        separator = "\\"
        key = normalized.replace("/", "\\").casefold()
        if len(key) > 1 and key.endswith("\\") and not re.fullmatch(r"[a-z]:\\", key):
            key = key.rstrip("\\")
    else:
        if not text.startswith("/") and not text.startswith("\\"):
            raise ValueError("workspace path must be absolute")
        normalized = posixpath.normpath(text.replace("\\", "/"))
        separator = "/"
        key = normalized.rstrip("/") or "/"
    return {
        "path": normalized,
        "key": key,
        "separator": separator,
        "windows": is_windows,
    }


def workspace_is_within(candidate_key: str, base_key: str, separator: str) -> bool:
    if candidate_key == base_key:
        return True
    prefix = base_key if base_key.endswith(separator) else base_key + separator
    return candidate_key.startswith(prefix)


def encode_workspace_header(path: str) -> str:
    return quote(str(path), safe="")


def decode_workspace_header(value: str) -> str:
    return unquote(str(value or "").strip())


def suggest_workspace_domain(
    path: str,
    existing_domains: Iterable[str] = (),
) -> str:
    normalized = normalize_workspace_path(path)
    display = str(normalized["path"])
    if normalized["windows"]:
        base = ntpath.basename(display.rstrip("\\/"))
        parent = ntpath.basename(ntpath.dirname(display.rstrip("\\/")))
    else:
        base = posixpath.basename(display.rstrip("/"))
        parent = posixpath.basename(posixpath.dirname(display.rstrip("/")))

    def clean(value: str) -> str:
        text = unicodedata.normalize("NFKC", value).casefold()
        text = _DOMAIN_FRAGMENT.sub("-", text).strip("-_")
        if not text or not text[0].isalpha():
            text = f"workspace-{text}" if text else "workspace"
        return text[:40].rstrip("-_") or "workspace"

    def usable(value: str, occupied: set[str]) -> bool:
        return (
            bool(_DOMAIN_ID.fullmatch(value))
            and value not in {"general"}
            and value not in occupied
        )

    occupied = {str(item).strip().lower() for item in existing_domains if str(item).strip()}
    base_candidate = clean(base)
    candidates: list[str] = []
    if base_candidate != "workspace" and (base_candidate != "p-memory" or not parent):
        candidates.append(base_candidate)
    if parent:
        candidates.append(clean(f"{parent}-{base}"))
        candidates.append(clean(f"{parent}-{base_candidate}"))
    candidates.append(clean(f"workspace-{base}"))
    candidates.append(clean(f"{base}-workspace"))
    for candidate in candidates:
        if usable(candidate, occupied):
            return candidate

    digest = hashlib.sha256(str(normalized["key"]).encode("utf-8")).hexdigest()
    stem = clean(base if base_candidate not in {"general", "workspace"} else "workspace")
    for length in (6, 8, 12, 40):
        suffix = f"-{digest[:length]}"
        candidate = (stem[: 40 - len(suffix)].rstrip("-_") or "workspace") + suffix
        if usable(candidate, occupied):
            return candidate
    return f"workspace-{digest[:32]}"
