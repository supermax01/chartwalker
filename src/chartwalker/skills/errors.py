"""Shared exception type for OpenEMR UI skills (zero database dependencies)."""

from __future__ import annotations


class SkillError(RuntimeError):
    """A skill could not complete; the message is shown to agents."""
