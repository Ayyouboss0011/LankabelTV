"""Tests for the unified search-source registry.

Plain script (no pytest in the project venv): run with
    .venv/bin/python tests/test_search_registry.py
"""

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from aniworld.sources.search_registry import (  # noqa: E402
    SEARCH_SOURCES,
    SEARCH_SOURCE_BY_KEY,
    SearchSource,
    get_source,
    resolve_site,
    search_all,
    search_source,
    source_labels,
)

FAILURES = []


def check(name, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}" + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def fake_source(key, label, results=None, delay=0.0, raise_exc=None, limit=None):
    def _search(keyword):
        if delay:
            time.sleep(delay)
        if raise_exc:
            raise raise_exc
        return list(results or [])

    return SearchSource(key, label, "test", _search, limit=limit if limit is not None else 50)


# ---------------------------------------------------------------- registry
def test_registry_shape():
    keys = [s.key for s in SEARCH_SOURCES]
    check("registry: keys unique", len(keys) == len(set(keys)), str(keys))
    expected = {
        "aniworld.to", "s.to", "megakino", "streamcloud",
        "filmpalast", "sweetfox", "cinejoy", "cinelite",
    }
    check("registry: all known sources present", expected.issubset(set(keys)),
          f"missing: {expected - set(keys)}")
    check("registry: every source has label", all(s.label for s in SEARCH_SOURCES))
    check("registry: every source has callable", all(callable(s.search) for s in SEARCH_SOURCES))
    check("registry: lookup by key", get_source("megakino") is SEARCH_SOURCE_BY_KEY["megakino"])
    check("registry: labels map", source_labels().get("s.to") == "S.to")


def test_registry_languages():
    german = {s.key for s in SEARCH_SOURCES if s.is_german}
    expected_german = {"aniworld.to", "s.to", "megakino", "streamcloud", "filmpalast"}
    check("languages: german sources", german == expected_german, str(german))
    check("languages: aniworld is german", SEARCH_SOURCE_BY_KEY["aniworld.to"].is_german)
    check("languages: aniworld de+en", set(SEARCH_SOURCE_BY_KEY["aniworld.to"].languages) == {"de", "en"})
    check("languages: streamcloud de only", set(SEARCH_SOURCE_BY_KEY["streamcloud"].languages) == {"de"})
    check("languages: sweetfox original", not SEARCH_SOURCE_BY_KEY["sweetfox"].is_german)
    check("languages: cinejoy original", not SEARCH_SOURCE_BY_KEY["cinejoy"].is_german)
    check("languages: cinelite original", not SEARCH_SOURCE_BY_KEY["cinelite"].is_german)


def test_resolve_site():
    check("resolve: both -> unified", resolve_site("both") == ("unified", None))
    check("resolve: all -> unified", resolve_site("all") == ("unified", None))
    check("resolve: empty -> unified", resolve_site("") == ("unified", None))
    check("resolve: None -> unified", resolve_site(None) == ("unified", None))
    mode, src = resolve_site("s.to")
    check("resolve: s.to -> single", mode == "single" and src is not None and src is SEARCH_SOURCE_BY_KEY["s.to"])
    mode, src = resolve_site("movies")
    check("resolve: movies alias -> megakino", mode == "single" and src is not None and src.key == "megakino")
    mode, src = resolve_site("unknown-site")
    check("resolve: unknown -> aniworld fallback", mode == "single" and src is not None and src.key == "aniworld.to")


# ---------------------------------------------------------------- search_source
def test_search_source_limit_and_errors():
    src = fake_source("lim", "Lim", results=[{"link": str(i)} for i in range(10)], limit=3)
    check("search_source: limit applied", len(search_source(src, "x")) == 3)

    boom = fake_source("boom", "Boom", raise_exc=RuntimeError("site down"))
    check("search_source: error swallowed", search_source(boom, "x") == [])


# ---------------------------------------------------------------- search_all
def test_search_all_merge_order_and_dedup():
    a = fake_source("a", "A", results=[{"link": "shared", "name": "a1"}, {"link": "only-a"}])
    b = fake_source("b", "B", results=[{"link": "shared", "name": "b1"}, {"link": "only-b"}])
    merged, errors = search_all("q", sources=[a, b], timeout=10)
    links = [m["link"] for m in merged]
    # Round-robin: a0, b0, a1 (b is exhausted after its single unique item)
    check("search_all: dedup + round-robin order", links == ["shared", "only-b", "only-a"], str(links))
    check("search_all: first source wins dedup", merged[0]["name"] == "a1")
    check("search_all: no errors", errors == {}, str(errors))


def test_search_all_round_robin_fairness():
    # One catalogue with many hits must not starve the others under the cap.
    import aniworld.sources.search_registry as reg

    many = fake_source("many", "Many", results=[{"link": f"m{i}", "site": "many"} for i in range(100)])
    few = fake_source("few", "Few", results=[{"link": "f0", "site": "few"}, {"link": "f1", "site": "few"}])
    old_cap = reg.UNIFIED_SEARCH_MAX_RESULTS
    reg.UNIFIED_SEARCH_MAX_RESULTS = 10
    try:
        merged, _ = search_all("q", sources=[many, few], timeout=10)
    finally:
        reg.UNIFIED_SEARCH_MAX_RESULTS = old_cap
    sites = [m.get("site") for m in merged]
    check("round-robin: small source survives the cap", sites.count("few") == 2, str(sites))
    check("round-robin: cap respected", len(merged) == 10, str(len(merged)))
    check("round-robin: interleaved start", sites[:2] == ["many", "few"], str(sites[:4]))


def test_search_all_partial_failure():
    # search_source swallows per-source exceptions (a broken catalogue must
    # never break the unified search); errors only carries timeouts.
    good = fake_source("good", "Good", results=[{"link": "g1"}])
    bad = fake_source("bad", "Bad", raise_exc=RuntimeError("nope"))
    merged, errors = search_all("q", sources=[good, bad], timeout=10)
    check("search_all: good source still returned", [m["link"] for m in merged] == ["g1"])
    check("search_all: broken source contributes nothing", "bad" not in errors, str(errors))


def test_search_all_timeout():
    slow = fake_source("slow", "Slow", results=[{"link": "s"}], delay=3.0)
    fast = fake_source("fast", "Fast", results=[{"link": "f"}])
    start = time.time()
    merged, errors = search_all("q", sources=[slow, fast], timeout=0.5)
    elapsed = time.time() - start
    check("search_all: timeout bounded", elapsed < 2.5, f"{elapsed:.1f}s")
    check("search_all: fast result kept", [m["link"] for m in merged] == ["f"], str(merged))
    check("search_all: timeout recorded", errors.get("slow") == "timeout", str(errors))


def main():
    tests = [
        test_registry_shape,
        test_registry_languages,
        test_resolve_site,
        test_search_source_limit_and_errors,
        test_search_all_merge_order_and_dedup,
        test_search_all_round_robin_fairness,
        test_search_all_partial_failure,
        test_search_all_timeout,
    ]
    for test in tests:
        print(f"\n== {test.__name__} ==")
        test()
    print("\n" + "=" * 50)
    if FAILURES:
        print(f"{len(FAILURES)} FAILURE(S): {FAILURES}")
        sys.exit(1)
    print("ALL TESTS PASSED")


if __name__ == "__main__":
    main()