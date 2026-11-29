"""Stable dedup keys shared by writes, backfill and lookup.

Keys are deliberately exact after normalization: they retain digits and
punctuation and only casefold/whitespace-normalize text.  A key is a digest of
the normalized fields, never a token bag, so template methods that differ only
by a number cannot collide.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from .knowledge import version_structure
from .manifest import nfc

KEY_NAME = "name"
KEY_METHOD = "method"
KEY_VERSION = 1


def text_key(value: Any) -> str:
    return " ".join(nfc(str(value)).casefold().split())


def list_key(values: list[str]) -> tuple[str, ...]:
    return tuple(sorted(text_key(item) for item in values))


def applicability_key(manifest: dict[str, Any]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    applicability = manifest.get("applicability") or {}
    return tuple(
        (field, list_key(applicability.get(field) or []))
        for field in ("harnesses", "operating_systems", "required_tools")
    )


def version_method(version: Any) -> str:
    structure = version_structure(version)
    if structure is not None:
        return text_key(structure["method"])
    return text_key(version["content"] or "")


def _digest(payload: Any) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def name_key(namespace: str, manifest: dict[str, Any]) -> str:
    return _digest([
        "dedup", KEY_VERSION, KEY_NAME, namespace,
        text_key(manifest["name"]), applicability_key(manifest),
    ])


def method_key(namespace: str, manifest: dict[str, Any], method: str) -> str:
    return _digest([
        "dedup", KEY_VERSION, KEY_METHOD, namespace, text_key(method),
        applicability_key(manifest), text_key(manifest.get("when_to_use", "")),
        list_key(manifest.get("not_for") or []),
    ])
