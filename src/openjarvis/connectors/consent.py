"""[custom] When each OAuth connector was last authorized, and Google's 7-day limit.

The Google OAuth app is in "Testing" mode, where refresh tokens expire 7 days
after consent. Token files do not record that moment, so the OAuth callback
writes it to ``<connectors>/oauth_consent.json`` and the usage panel warns a
day before it runs out.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Dict, Optional

CONSENT_FILE = "oauth_consent.json"
TESTING_TOKEN_LIFETIME_S = 7 * 24 * 3600


def _path(connectors_dir: Path) -> Path:
    return connectors_dir / CONSENT_FILE


def load_consents(connectors_dir: Path) -> Dict[str, float]:
    try:
        data = json.loads(_path(connectors_dir).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        str(k): float(v)
        for k, v in data.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    }


def record_consent(
    connectors_dir: Path, connector_id: str, at: Optional[float] = None
) -> None:
    data = load_consents(connectors_dir)
    data[connector_id] = time.time() if at is None else float(at)
    connectors_dir.mkdir(parents=True, exist_ok=True)
    path = _path(connectors_dir)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), "utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
