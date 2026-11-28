"""License-aware admission: a non-commercial source is off unless asked for.

The corpus stores text and quotes, so the license of every record decides what
the corpus may do with it later. The mapping is deliberately conservative:
only licences whose terms are known become "open"; anything else is "unknown",
and unknown is refused by default. Non-commercial licences are refused
unless the caller explicitly opts in, because a self-hosted open-source service
must not quietly inherit a non-commercial restriction from a search API.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["LicensePolicy", "classify_license"]

_NON_COMMERCIAL = re.compile(
    r"(?:^|[^a-z0-9])(?:nc|by[-_ ]?nc|nc[-_ ]?(?:sa|nd)|non[-_ ]?commercial)(?:[^a-z0-9]|$)"
)
_OPEN = re.compile(
    r"(?:^|[^a-z0-9])(?:cc0|cc[-_ ]?by|by[-_ ]?(?:sa|nd)|public[-_ ]?domain|"
    r"creativecommons\.org/licenses/by(?:[-/][a-z0-9.\-]*)?)(?:[^a-z0-9]|$)"
)


def _normalise(text: str) -> str:
    return " ".join((text or "").strip().lower().split())


def classify_license(text: str | None) -> str:
    """Map a license statement to one of open, non_commercial or unknown.

    The licence is matched as a token, not as a substring: "science" must not
    look like a non-commercial licence because it contains the letters nc.
    """
    normalised = _normalise(text or "")
    if not normalised:
        return "unknown"
    if _NON_COMMERCIAL.search(normalised):
        return "non_commercial"
    if _OPEN.search(normalised):
        return "open"
    return "unknown"


@dataclass(frozen=True)
class LicensePolicy:
    """Whether a record with this license may enter the corpus."""

    allow_non_commercial: bool = False
    allow_unknown: bool = False

    def decide(self, license_text: str | None) -> tuple[str, str | None]:
        """Return (allowed_use, rejection_reason); reason is None when admitted."""
        allowed_use = classify_license(license_text)
        if allowed_use == "non_commercial" and not self.allow_non_commercial:
            return allowed_use, (
                f"non-commercial license {license_text!r} is disabled;"
                " pass allow_non_commercial to admit it"
            )
        if allowed_use == "unknown" and not self.allow_unknown:
            shown = license_text if license_text and license_text.strip() else "unknown"
            return allowed_use, (
                f"license {shown!r} is unknown and not open; pass allow_unknown_license to admit it"
            )
        return allowed_use, None
