#!/usr/bin/env python3
"""Provider tests for LankabelTV.

Delegates to the repository-wide provider health check
(``provider_health_check.py`` at the repo root), which covers:

* STATIC: every entry in ``SUPPORTED_PROVIDERS`` has an importable
  extractor module exporting ``get_direct_link_from_<provider>`` with
  the expected ``embeded_<provider>_link`` signature. Providers without
  a dedicated module (e.g. HDFilme) fall back to generic yt-dlp
  extraction and are reported as warnings, not failures.
* LIVE: the full ``Episode.get_direct_link`` production path against
  current serienstream.to episodes, plus MegaKino stream listing.

The old version of this file hardcoded a handful of provider test URLs
that rotted over time. Live provider URLs are now discovered dynamically
from the current episode list, so the test never goes stale.

Run directly (no pytest needed):
    .venv/bin/python tests/test_providers.py
    .venv/bin/python tests/test_providers.py --no-live   # offline checks

Or via pytest, if installed:
    .venv/bin/pytest tests/test_providers.py
"""
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
sys.path.insert(0, os.path.join(REPO_ROOT, "src"))

import provider_health_check as phc  # noqa: E402


def test_static_provider_structure():
    """Every supported provider has a working extractor module."""
    results = phc.static_checks()
    failures = {name: r for name, r in results.items() if r["status"] == "FAIL"}
    assert not failures, f"Broken provider modules: {failures}"


def test_live_provider_extraction():
    """Live production path against current s.to episodes + MegaKino."""
    live = phc.live_checks(max_episodes=2)
    failures = {p: r for p, r in live["providers"].items() if r["status"] == "FAIL"}
    site_fails = [n for n in live["notes"] if "FAIL" in n]
    assert not failures, f"Provider extraction failed: {failures}"
    assert not site_fails, f"Site-level failures: {site_fails}"


if __name__ == "__main__":
    # Direct execution delegates to the health check tool (same CLI),
    # including its report formatting and exit codes.
    sys.argv[0] = "provider_health_check.py"
    phc.main()