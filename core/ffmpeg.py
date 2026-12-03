"""Resolve the system ffmpeg binary."""

from __future__ import annotations

import shutil


def resolve_ffmpeg_path(*, fallback_to_path: bool = True) -> str:
    """Return the system ffmpeg path (empty when not installed)."""
    if fallback_to_path:
        return str(shutil.which("ffmpeg") or "")
    return ""
