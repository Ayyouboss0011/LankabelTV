#!/usr/bin/env python3
"""LankabelTV provider health check.

Two layers:

1. STATIC  — every provider in ``SUPPORTED_PROVIDERS`` must have an
   importable extractor module exporting ``get_direct_link_from_<provider>``
   with the expected ``embeded_<provider>_link`` keyword argument.
   Providers without a dedicated module are reported as generic yt-dlp
   fallback (WARN, not FAIL).

2. LIVE    — fetch current episodes from serienstream.to, walk the real
   provider/language list of each episode and run the production path
   (``Episode.get_direct_link``) per provider, guarded by a per-call
   timeout. MegaKino movie stream listing is checked as a bonus.

Usage:
    .venv/bin/python provider_health_check.py             # static + live
    .venv/bin/python provider_health_check.py --no-live   # static only
    .venv/bin/python provider_health_check.py --json      # machine readable
    .venv/bin/python provider_health_check.py --history FILE   # append JSONL

Exit code: 0 = no failures, 1 = at least one FAIL.
"""
import argparse
import importlib
import importlib.util
import inspect
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(REPO_ROOT, "src"))

CALL_TIMEOUT_S = 300  # per extractor call in live checks (Filemoon PoW needs minutes)


def _git_commit():
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=10,
        )
        return out.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


# ---------------------------------------------------------------- static ----

def static_checks():
    """Verify extractor modules and dispatch signatures. No network."""
    from aniworld.config import SUPPORTED_PROVIDERS
    import aniworld.extractors as extractors

    results = {}

    # Every module in the provider package must import cleanly.
    provider_dir = os.path.join(REPO_ROOT, "src", "aniworld", "extractors", "provider")
    for fname in sorted(os.listdir(provider_dir)):
        if not fname.endswith(".py") or fname == "__init__.py":
            continue
        mod_name = f"aniworld.extractors.provider.{fname[:-3]}"
        try:
            importlib.import_module(mod_name)
        except Exception as err:
            results[f"module:{fname[:-3]}"] = {
                "status": "FAIL", "detail": f"import error: {type(err).__name__}: {err}",
            }

    for provider in SUPPORTED_PROVIDERS:
        lower = provider.lower()
        func_name = f"get_direct_link_from_{lower}"
        try:
            spec = importlib.util.find_spec(f"aniworld.extractors.provider.{lower}")
        except (ModuleNotFoundError, ImportError):
            spec = None
        except Exception:
            spec = None

        if spec is None:
            results[provider] = {
                "status": "WARN",
                "detail": "no dedicated module; generic yt-dlp fallback",
            }
            continue

        func = getattr(extractors, func_name, None)
        if func is None or not callable(func):
            results[provider] = {
                "status": "FAIL",
                "detail": f"module exists but '{func_name}' is not exported",
            }
            continue

        try:
            params = inspect.signature(func).parameters
            kwarg = f"embeded_{lower}_link"
            has_kwarg = kwarg in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
            if not has_kwarg:
                results[provider] = {
                    "status": "FAIL",
                    "detail": f"extractor missing '{kwarg}' parameter",
                }
                continue
        except (ValueError, TypeError):
            pass  # signature not introspectable; existence check is enough

        results[provider] = {"status": "OK", "detail": "module + extractor exported"}

    try:
        from aniworld.sources.sweetfox.client import SweetFoxClient  # noqa: F401
        from aniworld.sources.sweetfox.players import PLAYERS
        from aniworld.sources.sweetfox.resolver import resolve_best  # noqa: F401

        results["SweetFox"] = {
            "status": "OK",
            "detail": f"{len(PLAYERS)} players, browser resolver importable",
        }
    except Exception as err:  # noqa: BLE001
        results["SweetFox"] = {
            "status": "FAIL",
            "detail": f"{type(err).__name__}: {err}",
        }

    try:
        from aniworld.sources.browser_sources import BROWSER_SOURCES, resolve_browser_source  # noqa: F401

        for source in BROWSER_SOURCES.values():
            results[source.label] = {
                "status": "OK",
                "detail": (
                    f"browser source registered ({'headed' if source.headed else 'headless'})"
                ),
            }
    except Exception as err:  # noqa: BLE001
        results["BrowserSources"] = {
            "status": "FAIL",
            "detail": f"{type(err).__name__}: {err}",
        }

    return results


# ----------------------------------------------------------------- live -----

def _call_with_timeout(executor, fn: Callable[[], Any], timeout: float) -> Tuple[Any, Optional[str]]:
    """Run fn() in the shared executor with a timeout. Returns (value, error)."""
    future = executor.submit(fn)
    try:
        return future.result(timeout=timeout), None
    except FutureTimeout:
        return None, f"timeout after {timeout}s"
    except Exception as err:  # noqa: BLE001 — report everything
        return None, f"{type(err).__name__}: {err}"


def live_checks(max_episodes=2, timeout=CALL_TIMEOUT_S) -> Dict[str, Any]:
    """Exercise the real production path against current site data."""
    from aniworld.models import Episode
    from aniworld.search import fetch_sto_new_episodes
    from aniworld.config import SITE_LANGUAGE_CODES

    results: Dict[str, Dict[str, Any]] = {}   # provider -> per-call statuses
    notes: List[str] = []

    def record(provider: str, status: str, detail: str = ""):
        entry = results.setdefault(provider, {"statuses": {}, "details": []})
        entry["statuses"][status] = entry["statuses"].get(status, 0) + 1
        if status != "OK" and detail:
            entry["details"].append(detail[:300])

    executor = ThreadPoolExecutor(max_workers=2)

    def test_episode(ep, source: str):
        """Run every provider offered by one episode through get_direct_link."""
        # provider dict is keyed {provider: {language_id: redirect_url}};
        # get_direct_link wants language NAMES -> invert the site mapping.
        key_to_name = {v: k for k, v in SITE_LANGUAGE_CODES.get(ep.site, {}).items()}

        providers = dict(ep.provider or {})
        if not providers:
            notes.append(f"LIVE WARN: no providers listed for {ep.link} ({source})")
            return

        for provider, lang_dict in providers.items():
            for lang_id in list(lang_dict.keys())[:1]:  # first language per provider
                lang_name = key_to_name.get(lang_id) or str(lang_id)
                # Episode caches redirect/embed links; clear them so each
                # provider gets its own gate resolution (production resolves
                # one provider per Episode instance, otherwise one provider's
                # embed leaks into the next provider's test).
                ep.embeded_link = None
                ep.redirect_link = None
                link, err = _call_with_timeout(
                    executor,
                    lambda e=ep, p=provider, ln=lang_name: e.get_direct_link(provider=p, language=ln),
                    timeout,
                )
                if err is None and link:
                    record(provider, "OK")
                    continue
                if err is not None:
                    # Doodstream "encoding in queue" = the file is not available
                    # server-side yet; the extractor signals this with a
                    # distinctive message (it already fetched the page, so no
                    # extra request is needed). That is a data state, not a
                    # broken extractor — record SKIP so it cannot fail the run.
                    if provider == "Doodstream" and "file not ready: encoding in queue" in str(err):
                        record(provider, "SKIP",
                               f"{ep.link} [lang {lang_id}]: file unavailable (encoding in queue)")
                    else:
                        record(provider, "FAIL", f"{ep.link} [lang {lang_id}]: {err}")
                    continue
                # get_direct_link returned None: re-run low level for detail
                try:
                    detail_link = ep._get_direct_link_from_provider()
                    record(provider, "OK" if detail_link else "FAIL",
                           "" if detail_link else f"{ep.link} [lang {lang_id}]: returned None")
                except Exception as err2:
                    # get_direct_link swallows exceptions and returns None, so
                    # the real error surfaces here. Doodstream "file not ready
                    # (encoding in queue)" is a server-side file state, not an
                    # extractor failure -> record SKIP so it cannot fail the run.
                    if provider == "Doodstream" and "file not ready: encoding in queue" in str(err2):
                        record(provider, "SKIP",
                               f"{ep.link} [lang {lang_id}]: file unavailable (encoding in queue)")
                    else:
                        record(provider, "FAIL",
                               f"{ep.link} [lang {lang_id}]: {type(err2).__name__}: {err2}")

    try:
        # --- s.to: current new episodes ---
        episodes = fetch_sto_new_episodes(limit=max_episodes) or []
        if not episodes:
            notes.append("LIVE FAIL: fetch_sto_new_episodes returned no episodes")

        for ep_data in episodes:
            episode_url = ep_data.get("episode_url")
            if not episode_url:
                continue
            try:
                ep = Episode(link=episode_url)
                ep.auto_fill_details()
            except Exception as err:
                notes.append(f"LIVE FAIL: could not load {episode_url}: {type(err).__name__}: {err}")
                continue
            test_episode(ep, "s.to")

        # --- aniworld.to: one current anime episode for broader provider
        # coverage (Filemoon/Vidmoly/... which s.to episodes rarely list) ---
        try:
            from aniworld.search import fetch_popular_and_new_anime

            pn, err = _call_with_timeout(executor, fetch_popular_and_new_anime, timeout)
            if err or not pn:
                notes.append(f"ANIWORLD FAIL: popular/new list: {err or 'empty'}")
            else:
                # Popular first: established titles reliably have streams,
                # while fresh "new" uploads often do not (yet).
                candidates = (pn.get("popular") or []) + (pn.get("new") or [])
                slugs = [c.get("link") for c in candidates if c.get("link")][:8]
                loaded = False
                pages_ok = 0
                for slug in slugs:
                    aw_url = f"https://aniworld.to/anime/{slug}/staffel-1/episode-1"
                    try:
                        ep_aw = Episode(link=aw_url)
                        ep_aw.auto_fill_details()
                        pages_ok += 1
                    except Exception:
                        continue  # try the next candidate
                    if not ep_aw.provider:
                        continue  # episode not available yet; try next candidate
                    test_episode(ep_aw, "aniworld.to")
                    loaded = True
                    break
                if not loaded:
                    if pages_ok == 0:
                        notes.append("ANIWORLD FAIL: none of the candidate episodes could be loaded")
                    else:
                        notes.append(
                            f"ANIWORLD NOTE: {pages_ok} candidate episode pages parsed but none "
                            "had streams yet (fresh uploads); parser OK"
                        )
        except Exception as err:
            notes.append(f"ANIWORLD FAIL: {type(err).__name__}: {err}")

        # MegaKino bonus: movie stream listing must work
        try:
            from aniworld.search import fetch_megakino_new_movies
            from aniworld.megakino.megakino import MegakinoClient

            movies, err = _call_with_timeout(
                executor, lambda: fetch_megakino_new_movies(limit=1), timeout)
            if err or not movies:
                notes.append(f"MEGAKINO FAIL: movie list: {err or 'empty'}")
            else:
                streams, err = _call_with_timeout(
                    executor,
                    lambda: MegakinoClient().get_streams(movies[0]["url"]),
                    timeout,
                )
                if err or not streams:
                    notes.append(f"MEGAKINO FAIL: streams for {movies[0].get('url')}: {err or 'empty'}")
                else:
                    notes.append(f"MEGAKINO OK: {len(streams)} streams for {movies[0].get('name')}")
        except Exception as err:
            notes.append(f"MEGAKINO FAIL: {type(err).__name__}: {err}")

        # StreamCloud bonus: German movie list + DeVideoSRC streams +
        # Dropload extractor must produce an m3u8 direct link
        try:
            from aniworld.search import fetch_streamcloud_new_movies
            from aniworld.streamcloud.streamcloud import StreamCloudClient
            from aniworld.extractors.provider.dropload import (
                get_direct_link_from_dropload,
            )

            movies, err = _call_with_timeout(
                executor, lambda: fetch_streamcloud_new_movies(limit=1), timeout)
            if err or not movies:
                notes.append(f"STREAMCLOUD FAIL: movie list: {err or 'empty'}")
            else:
                streams, err = _call_with_timeout(
                    executor,
                    lambda: StreamCloudClient().get_streams(movies[0]["url"]),
                    timeout,
                )
                if err or not streams:
                    notes.append(
                        f"STREAMCLOUD FAIL: streams for {movies[0].get('url')}: {err or 'empty'}")
                else:
                    dropload = next(
                        (s for s in streams if s.get("provider") == "Dropload"), None)
                    if dropload is None:
                        notes.append(
                            f"STREAMCLOUD WARN: no Dropload source for "
                            f"{movies[0].get('name')} ({len(streams)} other streams)")
                    else:
                        direct, err = _call_with_timeout(
                            executor,
                            lambda: get_direct_link_from_dropload(
                                embeded_dropload_link=dropload["url"]),
                            timeout,
                        )
                        if err or not direct:
                            notes.append(
                                f"STREAMCLOUD FAIL: Dropload direct link: {err or 'empty'}")
                        elif "master.m3u8" not in direct:
                            notes.append("STREAMCLOUD FAIL: Dropload returned no m3u8")
                        else:
                            notes.append(
                                f"STREAMCLOUD OK: {len(streams)} streams, "
                                f"Dropload m3u8 for {movies[0].get('name')}")
        except Exception as err:
            notes.append(f"STREAMCLOUD FAIL: {type(err).__name__}: {err}")

        # Filmpalast bonus: movie list + item page server parsing must work
        try:
            from aniworld.search import fetch_filmpalast_new_movies
            from aniworld.filmpalast.filmpalast import FilmpalastClient

            movies, err = _call_with_timeout(
                executor, lambda: fetch_filmpalast_new_movies(limit=1), timeout)
            if err or not movies:
                notes.append(f"FILMPALAST FAIL: movie list: {err or 'empty'}")
            else:
                details, err = _call_with_timeout(
                    executor,
                    lambda: FilmpalastClient().get_item(movies[0]["url"]),
                    timeout,
                )
                if err or not details:
                    notes.append(
                        f"FILMPALAST FAIL: item for {movies[0].get('url')}: {err or 'empty'}")
                elif not details.get("servers"):
                    notes.append(
                        f"FILMPALAST FAIL: no servers for {movies[0].get('name')}")
                else:
                    notes.append(
                        f"FILMPALAST OK: {len(details['servers'])} servers "
                        f"({', '.join(s['provider'] for s in details['servers'])}) "
                        f"for {details.get('title') or movies[0].get('name')}")
        except Exception as err:
            notes.append(f"FILMPALAST FAIL: {type(err).__name__}: {err}")
    finally:
        executor.shutdown(wait=False)  # hung threads are killed via os._exit below

    # Fold per-call statuses into a per-provider verdict.
    live = {}
    for provider, entry in results.items():
        statuses = entry["statuses"]
        if statuses.get("OK"):
            verdict = "OK"
        elif statuses.get("FAIL"):
            verdict = "FAIL"
        else:
            # Only SKIP/WARN calls (e.g. every test file was server-side
            # unavailable). Not a provider failure — surface as SKIP so the
            # run stays green while the detail notes explain why.
            verdict = "SKIP"
        live[provider] = {
            "status": verdict,
            "calls": statuses,
            "details": entry["details"][:3],
        }
    return {"providers": live, "notes": notes}


# ---------------------------------------------------------------- report ----

def print_report(static, live, as_json=False):
    if as_json:
        print(json.dumps({"static": static, "live": live}, indent=2, default=str))
        return

    print("=" * 64)
    print("STATIC CHECKS")
    print("=" * 64)
    for name, res in sorted(static.items()):
        mark = {"OK": "ok  ", "WARN": "warn", "FAIL": "FAIL"}[res["status"]]
        print(f"  [{mark}] {name:<14} {res['detail']}")

    if live:
        print("=" * 64)
        print("LIVE CHECKS (serienstream.to episodes + MegaKino)")
        print("=" * 64)
        for name, res in sorted(live.get("providers", {}).items()):
            calls = ", ".join(f"{k}={v}" for k, v in res["calls"].items())
            mark = {"OK": "ok  ", "FAIL": "FAIL", "SKIP": "skip"}[res["status"]]
            print(f"  [{mark}] {name:<14} calls: {calls}")
            for d in res["details"]:
                print(f"         ! {d}")
        for note in live.get("notes", []):
            print(f"  - {note}")

    all_results = list(static.values()) + [v for v in (live or {}).get("providers", {}).values()]
    failures = [r for r in all_results if r.get("status") == "FAIL"]
    warns = [r for r in all_results if r.get("status") == "WARN"]
    skips = [r for r in all_results if r.get("status") == "SKIP"]
    print("=" * 64)
    print(f"SUMMARY: {len(all_results) - len(failures) - len(warns) - len(skips)} ok, "
          f"{len(warns)} warn, {len(skips)} skip, {len(failures)} FAIL")
    if any("FAIL" in n for n in (live or {}).get("notes", [])):
        print("SUMMARY: site-level FAILURES present (see notes above)")


def main():
    parser = argparse.ArgumentParser(description="LankabelTV provider health check")
    parser.add_argument("--no-live", action="store_true", help="skip live network checks")
    parser.add_argument("--json", action="store_true", help="JSON output")
    parser.add_argument("--episodes", type=int, default=2, help="episodes to test live (default 2)")
    parser.add_argument("--history", metavar="FILE", help="append one JSONL line to FILE")
    args = parser.parse_args()

    started = time.time()
    static = static_checks()
    live = None if args.no_live else live_checks(max_episodes=args.episodes)

    print_report(static, live, as_json=args.json)

    if args.history:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "commit": _git_commit(),
            "duration_s": round(time.time() - started, 1),
            "static": static,
            "live": live,
        }
        try:
            os.makedirs(os.path.dirname(os.path.abspath(args.history)), exist_ok=True)
            with open(args.history, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, default=str) + "\n")
        except Exception as err:
            print(f"(history write failed: {err})", file=sys.stderr)

    failed = any(r.get("status") == "FAIL" for r in static.values()) or any(
        r.get("status") == "FAIL" for r in (live or {}).get("providers", {}).values()
    ) or any("FAIL" in n for n in (live or {}).get("notes", []))

    # os._exit: extractor threads stuck in socket reads must not block exit.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()