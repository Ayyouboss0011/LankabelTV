#!/usr/bin/env python3
"""End-to-end test: aniworld.to v5 layout support (search, episodes, providers, gate, titles)."""
import sys, json, logging
sys.path.insert(0, "src")
logging.basicConfig(level=logging.WARNING)

results = []
def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(("PASS" if ok else "FAIL"), "-", name, ("| " + str(detail)[:200] if detail else ""))

# ---------- 1. Search ----------
from aniworld.search import search_anime, fetch_popular_and_new_anime
res = search_anime(keyword="bocchi", only_return=True, site="aniworld.to")
check("search returns list", isinstance(res, list) and len(res) > 0, f"{len(res) if isinstance(res, list) else res} results")
if isinstance(res, list) and res:
    first = res[0]
    check("search item fields", first.get("name") == "Bocchi the Rock!" and first.get("link") == "bocchi-the-rock", first)
    check("search cover", str(first.get("cover", "")).startswith("https://aniworld.to/media/images/channel/desktop/"), first.get("cover"))

res_jjk = search_anime(keyword="jujutsu", only_return=True, site="aniworld.to")
check("search jujutsu new slug", isinstance(res_jjk, list) and res_jjk and res_jjk[0].get("link") == "jujutsu-kaisen-anime", res_jjk[:1] if isinstance(res_jjk, list) else res_jjk)

# ---------- 2. Episode parsing (old + new URL format) ----------
from aniworld.models import Episode, get_anime_title_from_html
import requests as req

for label, url in [
    ("old /anime/stream/ URL", "https://aniworld.to/anime/stream/bocchi-the-rock/staffel-1/episode-1"),
    ("new /anime/ URL", "https://aniworld.to/anime/bocchi-the-rock/staffel-1/episode-1"),
]:
    ep = Episode(link=url)
    ep.auto_fill_details()
    check(f"{label}: languages", ep.language == [2, 3], ep.language)
    check(f"{label}: providers", set(ep.provider_name) == {"VOE", "Doodstream", "Filemoon", "Vidmoly"}, ep.provider_name)
    check(f"{label}: anime title", ep.anime_title == "Bocchi the Rock!", ep.anime_title)
    check(f"{label}: german episode title", "Rolling Bocchi" in (ep.title_german or ""), ep.title_german)

    # redirect + gate
    ep._selected_language = "German Sub"
    ep._selected_provider = "VOE"
    redir = ep.get_redirect_link()
    check(f"{label}: redirect link /r?t=", bool(redir) and "/r?t=" in redir, redir[:80] if redir else None)
    emb = ep.get_embeded_link()
    check(f"{label}: embedded link via gate", bool(emb) and "voe.sx" in emb, emb)

    # title extraction helper
    title = get_anime_title_from_html(ep.html, "aniworld.to")
    check(f"{label}: get_anime_title_from_html", title == "Bocchi the Rock!", title)

# ---------- 3. Direct link (VOE) ----------
ep = Episode(link="https://aniworld.to/anime/bocchi-the-rock/staffel-1/episode-1")
ep.auto_fill_details()
direct = ep.get_direct_link(provider="VOE", language="German Sub")
check("direct link VOE", bool(direct) and direct.startswith("http"), direct)

# ---------- 4. Season counts ----------
from aniworld.common import get_season_episode_count
counts = get_season_episode_count("bocchi-the-rock", "https://aniworld.to/anime/stream/bocchi-the-rock")
check("season episode count S1=12", counts.get(1) == 12, counts)
counts2 = get_season_episode_count("hell-teacher-jigoku-sensei-nube", "https://aniworld.to/anime/stream/hell-teacher-jigoku-sensei-nube")
check("multi-season count S1=13,S2>0", counts2.get(1) == 13 and counts2.get(2, 0) > 0, counts2)

# ---------- 5. Popular/New homepage ----------
pn = fetch_popular_and_new_anime()
check("popular items", len(pn.get("popular", [])) >= 5, f"{len(pn.get('popular', []))} popular")
check("new items", len(pn.get("new", [])) >= 3, f"{len(pn.get('new', []))} new")
if pn.get("popular"):
    p0 = pn["popular"][0]
    check("popular item fields", bool(p0.get("name")) and str(p0.get("cover","")).startswith("https://"), p0)

# ---------- 6. s.to support (site detection + new episodes shelf) ----------
from aniworld.search import fetch_sto_new_episodes

ep_sto = Episode(link="https://serienstream.to/serie/its-florida-man/staffel-1/episode-1")
check("s.to site auto-detect", ep_sto.site == "s.to", ep_sto.site)
ep_aw = Episode(link="https://aniworld.to/anime/bocchi-the-rock/staffel-1/episode-1")
check("aniworld site auto-detect", ep_aw.site == "aniworld.to", ep_aw.site)
ep_http = Episode(link="http://serienstream.to/serie/x/staffel-1/episode-1")
check("s.to http detect", ep_http.site == "s.to", ep_http.site)

# s.to episode: providers must use the s.to redirect host (regression: aniworld base was used)
ep_sto.auto_fill_details()
sto_redirects = [u for langs in ep_sto.provider.values() for u in langs.values()]
check(
    "s.to provider redirect host",
    bool(sto_redirects) and all(u.startswith("https://serienstream.to") for u in sto_redirects),
    sto_redirects[:2],
)

sto_eps = fetch_sto_new_episodes(limit=8)
check("sto new episodes list", isinstance(sto_eps, list) and len(sto_eps) > 0, f"{len(sto_eps) if isinstance(sto_eps, list) else sto_eps}")
if isinstance(sto_eps, list) and sto_eps:
    e0 = sto_eps[0]
    check(
        "sto episode fields",
        bool(e0.get("name")) and str(e0.get("series_url", "")).startswith("https://serienstream.to/serie/") and int(e0.get("episode", 0)) >= 1,
        e0,
    )
    check("sto episode cover", str(e0.get("cover", "")).startswith("https://serienstream.to/media/images/channel/desktop/"), e0.get("cover"))
    unique_slugs = {e["series_url"] for e in sto_eps}
    check("sto episodes deduped per series", len(unique_slugs) == len(sto_eps), f"{len(unique_slugs)}/{len(sto_eps)}")

# ---------- 7. MegaKino movies (front page "Movies" shelf) ----------
from aniworld.search import fetch_megakino_new_movies

mk = fetch_megakino_new_movies(limit=6)
check("megakino movies list", isinstance(mk, list) and len(mk) > 0, f"{len(mk) if isinstance(mk, list) else mk}")
if isinstance(mk, list) and mk:
    m0 = mk[0]
    check(
        "megakino movie fields",
        m0.get("media_type") == "movie" and str(m0.get("url", "")).startswith("http") and bool(m0.get("name")),
        {k: m0.get(k) for k in ("name", "year", "url", "media_type")},
    )
    check("megakino movie cover", str(m0.get("cover", "")).startswith("http"), m0.get("cover"))

# ---------- 8. Placeholder provider filter (s.to "Anbieter" artifact) ----------
# s.to renders placeholder buttons (data-provider-name="Provider", text
# "Anbieter", data-auto-embed="0") whose /r?t= gate answers 410 Gone.
# The parser must drop them; known providers with auto-embed="0" stay.
class _FakeHtmlResponse:
    def __init__(self, content: bytes):
        self.content = content

_ph_html = b"""<html><body>
<button class="link-box" type="button" data-play-url="/r?t=real" data-language-id="1" data-provider-name="VOE" data-auto-embed="1">VOE</button>
<button class="link-box" type="button" data-play-url="/r?t=dead" data-language-id="2" data-provider-name="Provider" data-auto-embed="0"><span class="text-white ms-1">Anbieter</span></button>
<button class="link-box" type="button" data-play-url="/r?t=known" data-language-id="1" data-provider-name="LoadX" data-auto-embed="0">LoadX</button>
</body></html>"""
ep_ph = Episode(link="https://serienstream.to/serie/filter-test/staffel-1/episode-1", site="s.to", html=_FakeHtmlResponse(_ph_html))
_ph_providers = ep_ph._get_providers_from_html()
check(
    "placeholder provider filtered",
    set(_ph_providers) == {"VOE", "LoadX"},
    _ph_providers,
)

# ---------- Summary ----------
failed = [r for r in results if not r[1]]
print("=" * 60)
print(f"{len(results) - len(failed)}/{len(results)} passed")
sys.exit(1 if failed else 0)