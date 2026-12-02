"""Shared UTF-8 and validation helpers for annotation infrastructure."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Iterable, Iterator


SCHEMA_VERSION = "1.0"

SENSITIVE_FILE_NAMES = {
    ".env", ".npmrc", ".pypirc", "credentials.json", "secrets.json",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
}
SENSITIVE_FILE_SUFFIXES = {".key", ".pem", ".p12", ".pfx"}
SECRET_PATTERNS = {
    "private key": re.compile(r"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "API token": re.compile(r"\b(?:sk|ghp|github_pat)_[A-Za-z0-9_-]{20,}\b"),
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def load_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def dump_json(path: str | Path, value: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def atomic_dump_json(path: str | Path, value: Any) -> None:
    """Atomically replace a UTF-8 JSON file in its existing directory.

    Build state is restart-critical.  A partially written state file is worse
    than a failed transition, so write a sibling temporary file and replace the
    destination only after the complete payload has reached disk.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    payload = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    with open(temporary, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)
    try:
        directory_fd = os.open(target.parent, os.O_RDONLY)
    except OSError:
        directory_fd = None
    if directory_fd is not None:
        try:
            os.fsync(directory_fd)
        except OSError:
            pass
        finally:
            os.close(directory_fd)


def iter_jsonl(path: str | Path) -> Iterator[tuple[int, Any]]:
    with Path(path).open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if line.strip():
                yield line_number, json.loads(line)


def write_jsonl(path: str | Path, records: Iterable[Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def detect_text_encoding(path: str | Path, limit: int = 65536) -> str | None:
    """Detect the small, explicit encoding set supported by safe sampling."""
    try:
        with Path(path).open("rb") as handle:
            raw = handle.read(limit)
    except OSError:
        return None
    if not raw:
        return "empty"
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    if b"\x00" in raw:
        return "unknown"
    for encoding in ("utf-8", "gb18030"):
        try:
            raw.decode(encoding)
            return encoding
        except UnicodeDecodeError:
            continue
    return "unknown"


def decode_bounded_text(raw: bytes, encoding: str) -> str:
    """Decode a byte prefix without replacement characters, trimming only a partial tail."""
    if encoding == "empty":
        return ""
    if encoding not in {"utf-8-sig", "utf-8", "utf-16", "gb18030"}:
        raise UnicodeError(f"unsupported or unknown text encoding: {encoding}")
    for trim in range(0, min(4, len(raw)) + 1):
        candidate = raw if trim == 0 else raw[:-trim]
        try:
            return candidate.decode(encoding)
        except UnicodeDecodeError as exc:
            if exc.end != len(candidate):
                raise
    raise UnicodeError(f"could not decode bounded prefix as {encoding}")


def portable_relative(path: Path, root: Path) -> str:
    return PurePosixPath(path.resolve().relative_to(root.resolve())).as_posix()


def is_absolute_path_string(candidate: str) -> bool:
    """Recognize absolute paths for both major path syntaxes on any host OS."""
    value = candidate.strip()
    if not value:
        return False
    lowered = value.lower()
    windows_path = PureWindowsPath(value)
    return (
        lowered.startswith("file://")
        or PurePosixPath(value).is_absolute()
        or windows_path.is_absolute()
        or bool(windows_path.drive)
    )


def resolve_relative_path(root: Path, candidate: str, *, must_exist: bool = True) -> Path:
    """Resolve a workspace-relative path and reject traversal outside root.

    Parent components are intentionally normalized by ``Path.resolve``.  A
    path such as ``a/../b/file.jsonl`` is therefore the same object as
    ``b/file.jsonl``; a path that resolves outside the workspace is still
    rejected.
    """
    if not isinstance(candidate, str) or not candidate.strip():
        raise ValueError("path must be a non-empty string")
    value = candidate.strip()
    if is_absolute_path_string(value):
        raise ValueError("absolute paths are not allowed")
    normalized = value.replace("\\", "/")
    root_resolved = root.resolve(strict=True)
    # Resolve lexically even when an intermediate component such as ``a`` is
    # absent in ``a/../b``; the final object is checked below when required.
    resolved = (root_resolved / Path(*PurePosixPath(normalized).parts)).resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError("path resolves outside the workspace") from exc
    if must_exist and not resolved.exists():
        raise ValueError("referenced path does not exist")
    return resolved


def find_absolute_paths(value: Any, pointer: str = "$") -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    if isinstance(value, dict):
        for key, item in value.items():
            findings.extend(find_absolute_paths(item, f"{pointer}.{key}"))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            findings.extend(find_absolute_paths(item, f"{pointer}[{index}]"))
    elif isinstance(value, str):
        candidate = value.strip()
        if is_absolute_path_string(candidate):
            findings.append({"path": pointer, "value": candidate})
    return findings


def find_packaging_hazards(root: Path) -> list[str]:
    """Find symlinks and high-confidence secret files/content before packaging."""
    hazards: list[str] = []
    root = root.resolve()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            hazards.append(f"symbolic link is not allowed: {rel}")
            continue
        if not path.is_file():
            continue
        lower_name = path.name.lower()
        if lower_name in SENSITIVE_FILE_NAMES or path.suffix.lower() in SENSITIVE_FILE_SUFFIXES:
            hazards.append(f"sensitive file is not allowed: {rel}")
            continue
        try:
            size = path.stat().st_size
        except OSError as exc:
            hazards.append(f"unreadable file cannot be packaged safely: {rel} ({exc})")
            continue
        if size > 2_000_000:
            continue
        try:
            content = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        for label, pattern in SECRET_PATTERNS.items():
            if pattern.search(content):
                hazards.append(f"possible {label} found in: {rel}")
                break
    return hazards


def make_report(errors: list[str], warnings: list[str], info: list[str] | None = None) -> dict[str, Any]:
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": warnings,
        "info": info or [],
    }


def configure_utf8_stdio() -> None:
    """Round 4.3.3.3.2 §4: every Agent-facing Python CLI must emit strict
    UTF-8 on stdout/stderr.  Reconfiguration is best-effort per stream and a
    failure NEVER downgrades to replacement decoding — output then simply
    stays UTF-8/ASCII-safe for the durable evidence consumers."""
    import sys

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="strict")
            except (OSError, ValueError):
                pass
