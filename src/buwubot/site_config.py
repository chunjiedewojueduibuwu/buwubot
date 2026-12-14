"""Externalized site configuration and LOCAL_DATA_DIR resolution.

When ``LOCAL_DATA_DIR`` is set (e.g. pointing to a sibling ``../local`` directory),
configuration, optional ``.env`` variables, and runtime data are loaded from there.
Otherwise, neutral fallback values from ``mock/site-config.json`` are used so the
public repository can run and be tested independently.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_SITE_CONFIG: dict[str, Any] = {
    "site_title": "BuwuBot",
    "brand_name": "BuwuBot",
    "app_title": "BuwuBot",
    "footer_note": "",
    "owner_relation_tags": [],
}


def local_root_from_env() -> Path | None:
    raw = os.environ.get("LOCAL_DATA_DIR", "").strip()
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def load_local_env(local_dir: Path | None = None) -> dict[str, str]:
    """Load simple KEY=VALUE pairs from ``<local_dir>/.env`` without overwriting existing env vars."""
    base = local_dir or local_root_from_env()
    if not base:
        return {}
    env_file = base / ".env"
    if not env_file.is_file():
        return {}
    loaded: dict[str, str] = {}
    for raw_line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key.startswith("export "):
            key = key.removeprefix("export ").strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key not in os.environ:
            os.environ[key] = value
            loaded[key] = value
    return loaded


def resolve_data_dir(explicit: Path | str | None = None) -> Path:
    """Resolve the runtime data directory from explicit argument, LOCAL_DATA_DIR, or default."""
    if explicit is not None and str(explicit).strip():
        return Path(explicit).expanduser().resolve()
    local_root = local_root_from_env()
    if local_root is not None:
        if (
            (local_root / "data").exists()
            or (local_root / "site-config.json").is_file()
            or (local_root / ".env").is_file()
        ):
            return (local_root / "data").resolve()
        return local_root
    return Path("data").resolve()


def _mock_site_config_path() -> Path:
    return Path(__file__).resolve().parents[2] / "mock" / "site-config.json"


def load_site_config(data_dir: Path | None = None) -> dict[str, Any]:
    """Load site branding/metadata from LOCAL_DATA_DIR, data_dir, or mock fallback."""
    candidates: list[Path] = []
    local_root = local_root_from_env()
    if local_root is not None:
        candidates.append(local_root / "site-config.json")
    if data_dir is not None:
        resolved = Path(data_dir).expanduser().resolve()
        candidates.append(resolved / "site-config.json")
        candidates.append(resolved.parent / "site-config.json")
    candidates.append(_mock_site_config_path())

    merged = dict(DEFAULT_SITE_CONFIG)
    merged["owner_relation_tags"] = []
    for path in candidates:
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("Ignoring invalid site-config at %s: %s", path, exc)
            continue
        if not isinstance(raw, dict):
            continue
        for key in ("site_title", "brand_name", "app_title", "footer_note"):
            val = raw.get(key)
            if isinstance(val, str) and (val.strip() or key == "footer_note"):
                merged[key] = val.strip()
        tags = raw.get("owner_relation_tags")
        if isinstance(tags, list):
            merged["owner_relation_tags"] = [
                str(item).strip() for item in tags if isinstance(item, str) and str(item).strip()
            ]
        break
    return merged


def public_site_config(site_config: dict[str, Any]) -> dict[str, str]:
    """Return only safe UI-facing branding fields."""
    return {
        "site_title": str(site_config.get("site_title") or DEFAULT_SITE_CONFIG["site_title"]),
        "brand_name": str(site_config.get("brand_name") or DEFAULT_SITE_CONFIG["brand_name"]),
        "footer_note": str(site_config.get("footer_note") or ""),
    }


def owner_relation_tag_set(site_config: dict[str, Any] | None = None) -> set[str]:
    tags = {"与管理者相处"}
    if site_config:
        for item in site_config.get("owner_relation_tags") or ():
            if isinstance(item, str) and item.strip():
                tags.add(item.strip())
    return tags
