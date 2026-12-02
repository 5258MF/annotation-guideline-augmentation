"""Lexical workspace-path integrity helpers for run-local protocol files.

These helpers intentionally inspect path components *before* Path.resolve()
can erase symlink identity.  They are not a general OS sandbox; they only
protect Creator-owned canonical protocol paths from symlink substitution.
"""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath


def lexical_workspace_path(root: Path, relative: str) -> Path:
    root = Path(root).resolve(strict=True)
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError("relative path must be a non-empty string")
    normalized = relative.replace("\\", "/")
    pure = PurePosixPath(normalized)
    if pure.is_absolute() or not pure.parts or any(part in {"", ".", ".."} for part in pure.parts):
        raise ValueError("relative path must be canonical and traversal-free")
    return root.joinpath(*pure.parts)


def _lexists(path: Path) -> bool:
    return os.path.lexists(path)


def require_directory_chain(root: Path, relative: str, *, create: bool = False) -> Path:
    """Return a lexical directory path after checking every component."""
    root = Path(root).resolve(strict=True)
    target = lexical_workspace_path(root, relative)
    current = root
    for part in target.relative_to(root).parts:
        current = current / part
        if _lexists(current):
            if current.is_symlink():
                raise ValueError(f"path component must not be a symlink: {current.relative_to(root).as_posix()}")
            if not current.is_dir():
                raise ValueError(f"path component must be a directory: {current.relative_to(root).as_posix()}")
        elif create:
            current.mkdir()
            if current.is_symlink() or not current.is_dir():
                raise ValueError(f"created path component is not a real directory: {current.relative_to(root).as_posix()}")
        else:
            raise ValueError(f"directory path does not exist: {current.relative_to(root).as_posix()}")
    return target


def preflight_directory_chain(root: Path, relative: str) -> Path:
    """Read-only lexical directory-chain preflight.

    Walks the lexical components under ``root`` and verifies every ALREADY
    EXISTING component: a symlink, wrong type or escaping segment fails closed
    immediately.  Verification STOPS at the first LEGAL missing component (the
    rest simply does not exist yet); nothing is ever created here and
    ``Path.resolve()`` must never mask symlink identity of any component.

    This function only validates path geometry and never creates components."""
    target = lexical_workspace_path(root, relative)
    resolved_root = Path(root).resolve(strict=True)
    current = resolved_root
    for part in target.relative_to(resolved_root).parts:
        current = current / part
        if _lexists(current):
            if current.is_symlink():
                raise ValueError(f"path component must not be a symlink: {current.relative_to(resolved_root).as_posix()}")
            if not current.is_dir():
                raise ValueError(f"path component must be a directory: {current.relative_to(resolved_root).as_posix()}")
        else:
            break  # first legal missing component: deeper state is unknown
    return target


def prepare_regular_file_target(root: Path, relative: str) -> Path:
    """Prepare non-symlink parent directories for exclusive file creation."""
    target = lexical_workspace_path(root, relative)
    parent_relative = target.parent.relative_to(Path(root).resolve(strict=True)).as_posix()
    if parent_relative != ".":
        require_directory_chain(root, parent_relative, create=True)
    if _lexists(target):
        if target.is_symlink():
            raise ValueError("target file must not be a symlink")
        raise FileExistsError(str(target))
    return target


def require_regular_file(root: Path, relative: str) -> Path:
    """Require every parent plus the file itself to be non-symlink objects."""
    root = Path(root).resolve(strict=True)
    target = lexical_workspace_path(root, relative)
    parent_relative = target.parent.relative_to(root).as_posix()
    if parent_relative != ".":
        require_directory_chain(root, parent_relative, create=False)
    if not _lexists(target):
        raise ValueError("referenced file does not exist")
    if target.is_symlink() or not target.is_file():
        raise ValueError("referenced file must be a non-symlink regular file")
    return target
