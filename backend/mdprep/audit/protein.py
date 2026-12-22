"""Protein and system detectors. Each returns Fault objects for the catalog codes it owns."""

from __future__ import annotations

from backend.mdprep.audit.schema import ChainStrip

DETECTORS: tuple = ()


def strips(inp) -> list[ChainStrip]:
    return []
