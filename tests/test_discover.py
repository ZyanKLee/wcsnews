import base64
import json
import shutil
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import httpx
import pytest

from tests.test_candidates import FakeGit, FakeGitHub, TODAY, issue_for  # noqa: F401
from wcsnews import candidates as c
from wcsnews.memory import Memory
from wcsnews import discover as d
from wcsnews.actors import Actor, Actors, address_for

REAL_DATA = Path(__file__).parent.parent / "data"
UC = "UC" + "c" * 22


def page(title="Seite", body="", feed="", lang="de", site_name="", desc="", links=""):
    head = f"<title>{title}</title>"
    head += f'<meta property="og:site_name" content="{site_name}">' if site_name else ""
    head += f'<meta name="description" content="{desc}">' if desc else ""
    head += f'<link rel="alternate" type="application/rss+xml" href="{feed}">' if feed else ""
    return f'<html lang="{lang}"><head>{head}</head><body>{links}{body}</body></html>'.encode()


def rss(n=8, last=TODAY - timedelta(days=2), title="West Coast Swing Abend {i} in Stuttgart"):
    items = "".join(f"<item><title>{title.format(i=i)}</title><link>https://x.example/{i}</link>"
                    f"<pubDate>{(last - timedelta(days=7 * i)).strftime('%a, %d %b %Y')} 10:00:00 +0000</pubDate></item>"
                    for i in range(n))
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{items}</channel></rss>'.encode()


def client(routes):
    calls = []

    def handler(request):
        calls.append(str(request.url))
        body = routes.get(str(request.url).split("&sp=")[0])
        if body is None:
            body = next((v for k, v in routes.items() if str(request.url).startswith(k)), None)
        return httpx.Response(200, content=body, headers={"content-type": "text/html"}) if body is not None else httpx.Response(404)

    http = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    http.calls = calls
    return http


@pytest.fixture
def data(tmp_path):
    shutil.copytree(REAL_DATA / "akteure", tmp_path / "akteure")
    for name in ("blocklist.toml", "geocache.json"):
        shutil.copy(REAL_DATA / name, tmp_path / name)
    (tmp_path / "rejected.toml").write_text("# leer\n", encoding="utf-8")  # die echte Datei füllt der Automat
    return tmp_path


def write_events(data, rows):
    events = [{"title": t, "day": "2026-12-30", "url": u, "city": city, "type": kind, "source": "FOMO.dance"}
              for t, u, city, kind in rows]
    (data / "events.json").write_text(json.dumps({"updated": "x", "events": events}), encoding="utf-8")


PLACES = {"Stuttgart", "Leipzig", "Linz"}


# --- Seiten ---


def test_read_page_extracts_name_feed_language_and_links():
    http = client({"https://neu.example/": page(title="Home | WCS Leipzig", feed="/feed.xml", lang="de-DE", links='<a href="/a">A</a>')})
    p = d.read_page(http, "https://neu.example/")
    assert p.feed == "https://neu.example/feed.xml" and p.lang == "de" and d.site_name(p) == "WCS Leipzig"
    assert p.links == [("https://neu.example/a", "A")]
    assert d.read_page(client({}), "https://neu.example/") is None


@pytest.mark.parametrize("title,expected", [("willkommen!", "neu.example"), ("Startseite - Swing Linz", "Swing Linz")])
def test_generic_titles_fall_back(title, expected):
    assert d.site_name(d.Page(url="https://neu.example/", title=title)) == expected


@pytest.mark.parametrize("name,url,expected", [
    ("Westie Community finde dein nächstes West Coast Swing / WCS Event!", "https://westiecommunity.de/", "Westie Community"),
    ("West Coast Swing Linz – tanz mit uns", "https://www.wcs-linz.at/", "West Coast Swing Linz"),
    ("Swing Linz e. V. – tanz mit uns", "https://swinglinz.at/", "Swing Linz e. V."),
    ("Tanzen München: jeden Tag", "https://tanzen-muenchen.de/", "Tanzen München"),
    ("Tanzen München: jeden Tag", "https://tanzen-münchen.de/", "Tanzen München"),
    ("FOMO.dance – nichts verpassen", "https://fomo.dance/", "FOMO.dance"),
    ("Broam – Der Podcast", "https://broam.de/", "Broam"),
    ("Swing Club Wien", "https://swing.at/", "Swing Club Wien"),  # ein Wort allein belegt nichts
    ("Tanz mit uns bei Swing Linz", "https://swinglinz.at/", "Tanz mit uns bei Swing Linz"),  # nur der Anfang zählt
    ("West Coast Swing Karlsruhe e.V.", "https://www.wcs-ka.de/", "West Coast Swing Karlsruhe e.V."),
])
def test_name_ends_where_the_domain_ends(name, url, expected):
    assert d.site_name(d.Page(url=url, site_name=name)) == expected


def test_card_tells_what_was_cut_from_the_name():
    http = client({"https://neueseite.example/": page(site_name="Neue Seite für alle in Linz", body="Linz")})
    got = d.site_candidate(http, "https://neueseite.example/", PLACES, "Test")
    assert got.name == "Neue Seite" and got.facts["Name"] == "gekürzt aus „Neue Seite für alle in Linz“"


def test_site_candidate_kinds_and_feed_check():
    feed = "https://neu.example/feed.xml"
    ok = client({"https://neu.example/": page(title="WCS Leipzig", feed=feed, body="Tanzen in Leipzig"), feed: rss()})
    got = d.site_candidate(ok, "https://neu.example/x/y", PLACES, "Test")
    assert (got.kind, got.region, got.feed, got.url) == ("community", "Leipzig", feed, "https://neu.example/")
    blog = client({"https://neu.example/": page(title="Blog", feed=feed, body="nichts"), feed: rss()})
    assert d.site_candidate(blog, "https://neu.example/", PLACES, "Test").kind == "blog"
    assert d.site_candidate(client({"https://neu.example/": page(body="nichts")}), "https://neu.example/", PLACES, "T") is None
    broken = client({"https://neu.example/": page(feed=feed, body="Leipzig"), feed: b"<html>kein Feed"})
    assert d.site_candidate(broken, "https://neu.example/", PLACES, "T").feed == ""  # kaputter Feed fällt weg


def test_group_on_shared_host_keeps_its_page_and_label():
    url = "https://bildung.example/kurse/wcs?utm=1"
    http = client({"https://bildung.example/kurse/wcs": page(title="Volkshochschule", body="Linz", feed="/feed")})
    got = d.site_candidate(http, url, PLACES, "T", label="WestCoastSwing Linz")
    assert got.url == "https://bildung.example/kurse/wcs" and got.name == "WestCoastSwing Linz" and got.feed == ""


# --- Wege ---


def test_events_gaps_first_then_rest_skipping_known_and_platforms(data):
    write_events(data, [
        ("A", "https://wcs-leipzig.example/e1", "Linz", "party"),
        ("B", "https://wcs-leipzig.example/e2", "Linz", "party"),
        ("C", "https://fomo.dance/", "Linz", "party"),
        ("D", "https://wcsstuttgart.dance/e", "Stuttgart", "party"),
        ("E", "https://www.facebook.com/x", "Linz", "party"),
        ("F", "https://stuttgart-neu.example/e", "Stuttgart", "party"),
    ])
    sites = {f"https://{h}/": page(title=h, body="x") for h in ("wcs-leipzig.example", "stuttgart-neu.example")}
    found = list(d.from_events(client(sites), data, PLACES, ["facebook.com", "fomo.dance"], gaps=True))
    assert [(x.url, x.region) for x in found] == [("https://wcs-leipzig.example/", "Linz")]
    assert "2 Termine" in found[0].facts["Fundort"] and "noch keine Community" in found[0].facts["Fundort"]
    rest = list(d.from_events(client(sites), data, PLACES, ["facebook.com", "fomo.dance"], gaps=False))
    assert [x.url for x in rest] == ["https://stuttgart-neu.example/"]  # Stuttgart hat schon eine Community


def test_festival_hosts_become_event_sites(data):
    write_events(data, [("Fest", "https://fest.example/", "Linz", "festival")])
    [found] = d.from_events(client({"https://fest.example/": page(body="x")}), data, PLACES, [], gaps=True)
    assert found.site_kind == "event"


def test_dates_all_over_the_place_make_a_calendar_and_one_festival_changes_nothing(data):
    url = "https://kalender.example/"
    rows = [("Party", url, "Linz", "party"), ("Social", url, "Linz", "party"), ("Abend", url, "Wels", "party"), ("Fest", url, "Leipzig", "festival")]
    write_events(data, rows)
    [found] = d.from_events(client({url: page(body="x")}), data, PLACES, [], gaps=True)
    assert (found.site_kind, found.region) == ("info", "Überregional")
    write_events(data, rows + [("Kurs", url, "Linz", "party")])  # Linz überwiegt: eine Gruppe, die auch auswärts tanzt
    [found] = d.from_events(client({url: page(body="x")}), data, PLACES, [], gaps=True)
    assert (found.site_kind, found.region) == ("community", "Linz")


@pytest.mark.parametrize("name,description,region", [
    ("Westie Community", "Partys und Workshops", ""), ("Westies", "Termine in Bayern", "Bayern"), ("Swing Ruhrgebiet", "", "Ruhrgebiet"),
    ("WCS Leipzig", "Termine", "Leipzig"), ("Swing", "Termine in Leipzig", ""), ("Swing", "Für Deutschland", ""), ("Swing", "Mehr auf swing.de", ""), ("Swing", "Für NRW", "Nordrhein-Westfalen"),
    ("Swing", "Für Österreich und die Schweiz", ""),
])
def test_a_calendar_covers_a_region_only_if_it_says_so(name, description, region):
    assert d.calendar_region(name, description, PLACES) == region


@pytest.mark.parametrize("host,title,expected", [
    ("baroqueswing.example", "Baroque Swing 2027", "event"), ("swingvester.example", "Swingvester", "event"),
    ("wcsgermanopen.example", "German Open WCS 2027", "event"), ("switchxperience.example", "SwitchXperience", "event"),
    ("colognecallingwcs.example", "Cologne Calling - WSDC Trial Event", "event"), ("wcs-festival.example", "WCS Festival 2027", "event"),
    ("wcs-linz.example", "Workshop Weekend mit Anna Muster", ""),  # eine Gruppe mit einem Workshop-Wochenende
    ("wcs-linz.example", "Linz Workshop Weekend", ""),  # die Stadt belegt nichts
])
def test_a_festival_site_bears_the_name_of_its_event(host, title, expected):
    entry = d.event_hosts([{"title": title, "day": "2027-01-01", "url": f"https://{host}/", "city": "Linz", "type": "festival"}], [])[host]
    assert d.kind_by_events(entry, host) == expected


def test_many_festivals_make_a_calendar_and_several_days_count_without_the_label(data):
    url = "https://kalender.example/"
    write_events(data, [("Kalender Swing", url, "Linz", "festival"), ("Swing Leipzig", url, "Leipzig", "festival")])
    [found] = d.from_events(client({url: page(body="x")}), data, PLACES, [], gaps=True)
    assert (found.site_kind, found.region) == ("info", "Überregional")
    longer = {"title": "Chaos Swing", "day": "2027-01-01", "end_day": "2027-01-03", "url": "https://chaos.example/", "type": "sonstiges"}
    assert d.kind_by_events(d.event_hosts([longer], [])["chaos.example"], "Chaos Swing") == "event"


def test_idn_hosts_are_the_same_host():
    assert d.host_of("https://www.tanzschule-münchen.de/x") == d.host_of("https://xn--tanzschule-mnchen-e3b.de/")


def test_links_find_youtube_and_wcs_pages_but_not_referrals_or_known(data):
    sites = tmp_sites(data, "https://wcs-start.example/")
    start = page(title="Start", links=(
        '<a href="https://www.youtube.com/@swingkanal">Kanal</a>'
        '<a href="https://wcs-nachbar.example/">Nachbarn</a>'
        '<a href="https://wordpress.example/?ref=west-coast-swing.net">Powered by</a>'
        '<a href="https://wcsstuttgart.dance/">Stuttgart</a>'
        '<a href="https://other.example/">Sonstiges</a>'))
    yt = f'<html><head><meta property="og:title" content="Swing Kanal"><link rel="canonical" href="https://www.youtube.com/channel/{UC}"></head></html>'.encode()
    http = client({"https://wcs-start.example/": start, "https://www.youtube.com/@swingkanal": yt,
                   "https://wcs-nachbar.example/": page(title="Nachbarn", body="Leipzig")})
    found = [f for channels in (True, False) for f in d.from_links(http, data, PLACES, [], channels=channels)]
    assert [(f.kind, f.youtube or f.url) for f in found] == [("youtube", UC), ("community", "https://wcs-nachbar.example/")]
    assert found[0].name == "Swing Kanal" and found[0].facts["Fundort"].startswith("Verlinkt von")


def tmp_sites(data, *urls):
    """Ersetzt die Sammlung. Akteure ohne Eintrag darin bleiben, WCS Stuttgart bleibt bekannt."""
    actors = Actors(data)
    for actor in actors:
        if actor.listed and actor.id != "wcs-stuttgart":
            (data / "akteure" / f"{actor.id}.toml").unlink()
        elif actor.listed:
            actors.save(replace(actor, listed=False))
    for n, url in enumerate(urls):
        actor = Actor(f"s{n}", f"S{n}", True, "Bonn", "community", "Gruppe.", addresses=(address_for(url),))
        (data / "akteure" / f"s{n}.toml").write_text(actor.render(), encoding="utf-8")
    return urls


def test_search_youtube_and_web_parsers():
    results = f'..."channelRenderer":{{"channelId":"{UC}"}}..."channelRenderer":{{"channelId":"{UC}"}}'
    http = client({"https://www.youtube.com/results": results.encode()})
    assert d.search_youtube(http, "q") == [f"https://www.youtube.com/channel/{UC}"]
    target = base64.urlsafe_b64encode(b"https://wcs-hit.example/").decode().rstrip("=")
    html_ = (f'<h2><a href="https://www.bing.com/ck/a?!&amp;&amp;p=1&amp;u=a1{target}&amp;ntb=1">West Coast Swing Hit</a></h2>'
             '<h2><a href="https://direct.example/">Direkt</a></h2>').encode()
    assert d.search_web(client({"https://www.bing.com/search": html_}), "q") == [
        ("https://wcs-hit.example/", "West Coast Swing Hit"), ("https://direct.example/", "Direkt")]
    assert d.search_web(client({}), "q") == [] and d.search_youtube(client({}), "q") == []


def test_search_keeps_only_wcs_hits_and_skips_known(data):
    bing = ('<h2><a href="https://wcs-treffer.example/">West Coast Swing Treffer</a></h2>'
            '<h2><a href="https://wetter.example/">Wetter heute</a></h2>'
            '<h2><a href="https://wcsstuttgart.dance/">WCS Stuttgart</a></h2>').encode()
    http = client({"https://www.bing.com/search": bing, "https://wcs-treffer.example/": page(title="Treffer", body="Leipzig")})
    found = list(d.from_search(http, data, PLACES, [], ["Leipzig"], gaps=True))
    assert [(f.url, f.region) for f in found] == [("https://wcs-treffer.example/", "Leipzig")]


def test_all_ways_report_each_find_once(data):
    write_events(data, [("A", "https://wcs-doppelt.example/e", "Linz", "party")])
    tmp_sites(data, "https://wcs-start.example/")
    site = page(title="Doppelt", body="Leipzig")
    http = client({"https://wcs-doppelt.example/": site, "https://wcs-start.example/": page(links='<a href="https://wcs-doppelt.example/">WCS</a>')})
    assert [f.url for f in d.candidates(http, data)].count("https://wcs-doppelt.example/") == 1


# --- Der Lauf ---


def test_run_does_not_search_without_free_slots(data):
    gh = FakeGitHub([issue_for(d.Candidate(kind="blog", name=f"B{n}", url=f"https://b{n}.example/"), number=n) for n in range(1, 6)])
    http = client({})
    log = d.run(gh, FakeGit(), data, http, None, TODAY)
    assert "entfällt" in log[0] and http.calls == [] and gh.log == []


def run_world(data, hosts, slots_taken=0):
    """Eine Welt mit Veranstaltern `hosts`: jeder hat eine saubere Seite mit Feed."""
    write_events(data, [(f"E{n}", f"https://{h}/e", f"Linz", "party") for n, h in enumerate(hosts)])
    routes = {}
    for h in hosts:
        routes[f"https://{h}/"] = page(title=h, body="West Coast Swing in Leipzig", feed=f"https://{h}/feed")
        routes[f"https://{h}/feed"] = rss()
    gh = FakeGitHub([issue_for(d.Candidate(kind="blog", name=f"B{n}", url=f"https://b{n}.example/"), number=n) for n in range(1, slots_taken + 1)])
    git = FakeGit()
    return gh, git, client(routes)


def test_run_stops_when_slots_are_full(data):
    gh, git, http = run_world(data, [f"wcs{n}.example" for n in range(6)], slots_taken=1)
    log = d.run(gh, git, data, http, None, TODAY)
    assert [e[0] for e in gh.log].count("issue") == 2 and "2 Issues" in log[-1]  # von 4 freien Plätzen gehören 2 den Tanzenden


def test_run_gives_up_after_budget_and_publishes_rejections_once(data):
    # Jeder Fund besteht nur aus Werbung und wird abgelehnt: nach 5 Prüfungen je Platz ist Schluss
    hosts = [f"wcs{n}.example" for n in range(12)]
    write_events(data, [(f"E{n}", f"https://{h}/e", "Linz", "party") for n, h in enumerate(hosts)])
    routes = {}
    for h in hosts:
        routes[f"https://{h}/"] = page(title=h, feed=f"https://{h}/feed")
        routes[f"https://{h}/feed"] = rss(title="Swing Kurs {i}: 20 % Rabatt")
    gh, git = FakeGitHub([issue_for(d.Candidate(kind="blog", name=f"B{n}", url=f"https://b{n}.example/"), number=n) for n in range(1, 3)]), FakeGit()
    log = d.run(gh, git, data, client(routes), None, TODAY)
    assert "Geprüft 5:" in log[-1] and "5 abgelehnt" in log[-1]
    assert len([x for x in git.calls if x[0] == "push-main"]) == 1
    assert len([r for r in Memory(data).rejections() if "Werbung" in r["reason"]]) == 5


def test_run_survives_site_that_redirects_to_http(data):
    gh, git, _ = run_world(data, ["wcs-gut.example"])
    write_events(data, [("A", "https://wcs-alt.example/e", "Linz", "party"), ("A2", "https://wcs-alt.example/e", "Linz", "party"),
                        ("B", "https://wcs-gut.example/e", "Linz", "party")])
    good = page(title="Gut", body="West Coast Swing in Linz, Österreich")

    def handler(request):
        url = str(request.url)
        if url == "https://wcs-alt.example/":
            return httpx.Response(301, headers={"location": "http://wcs-alt.example/"})
        if url in ("http://wcs-alt.example/", "https://wcs-gut.example/"):
            return httpx.Response(200, content=good, headers={"content-type": "text/html"})
        return httpx.Response(404)

    http = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    log = d.run(gh, git, data, http, None, TODAY)
    assert "unbrauchbar" in log[0] and "1 Issues" in log[-1]


BLOCKED = b"<html><head><title>One moment, please...</title></head><body>Loading</body></html>"


def test_bot_protection_page_is_named_as_such_and_never_taken_for_content(data):
    write_events(data, [("WCS Party", "https://tanzschule-m\u00fcnchen.example/x", "Linz", "party"),
                        ("Sommerball", "https://tanzschule-m\u00fcnchen.example/y", "Linz", "party")])
    http = client({"https://xn--tanzschule-mnchen-e3b.example/": BLOCKED})
    [found] = d.from_events(http, data, PLACES, [], gaps=True)
    assert found.name == "tanzschule-m\u00fcnchen.example" and found.lang == "de"
    seen = {}
    result = d.check(found, http, lambda cd, rev: seen.update(cd.facts, **rev.facts) or ("ok", "hat Partys"), PLACES, [], TODAY)
    assert result.verdict == "ok" and "nicht lesbar" in result.facts["Startseite"]
    assert seen["Termine, etwa"] == "WCS Party \u00b7 Sommerball"  # Copilot sieht die Termine


def test_event_titles_prove_the_dance_when_the_homepage_is_silent():
    http = client({"https://neu.example/": page(title="Tanzen", body="Salsa und Tango")})
    base = dict(kind="community", name="T", url="https://neu.example/", region="Linz")
    silent = d.check(d.Candidate(**base), http, None, PLACES, [], TODAY)
    proven = d.check(d.Candidate(**base, facts={"Termine, etwa": "WCS Party"}), http, None, PLACES, [], TODAY)
    assert (silent.verdict, proven.verdict) == ("wait", "ok")


@pytest.mark.parametrize("feed,kept", [
    (rss(), True), (rss(title="Wanderung {i}"), False), (rss(last=TODAY - timedelta(days=500)), False), (rss(n=0), False)])
def test_feed_is_only_proposed_when_it_is_alive_and_about_wcs(feed, kept):
    assert bool(d.working_feed(client({"https://x.example/feed": feed}), "https://x.example/feed", "X")) is kept


def test_a_possible_dance_school_always_goes_to_the_model_with_the_homepage_text():
    body = "West Coast Swing, Salsa und Hochzeitskurse in unserer Tanzschule <script>var geheim</script>"
    http = client({"https://neu.example/": page(title="T", body=body), "https://neu.example/feed": rss()})
    seen = []

    def judge(cd, review):
        seen.append(review.excerpt)
        return "reject", "kommerzielle Tanzschule"

    for feed in ("", "https://neu.example/feed"):  # auch ein tadelloser Feed macht aus ihr keine Community
        cd = d.Candidate(kind="community", name="T", url="https://neu.example/", region="Linz", feed=feed)
        assert d.check(cd, http, judge, PLACES, [], TODAY).verdict == "reject"
        assert d.check(cd, http, None, PLACES, [], TODAY).verdict == "wait"
    assert "Hochzeitskurse" in seen[0] and "geheim" not in seen[0]


def test_a_group_without_school_hints_needs_no_model():
    http = client({"https://neu.example/": page(title="T", body="West Coast Swing Stammtisch")})
    assert d.check(d.Candidate(kind="community", name="T", url="https://neu.example/", region="Linz"), http, None, PLACES, [], TODAY).verdict == "ok"


def test_the_model_sees_that_a_page_belongs_to_a_club_even_from_the_footer():
    body = "West Coast Swing, Boogie. Keine Tanzschule. " + "x " * 2000 + "Impressum: RRC Linz e.V., Vorstand"
    seen = []
    d.check(d.Candidate(kind="community", name="RRC", url="https://neu.example/", region="Linz"),
            client({"https://neu.example/": page(title="T", body=body)}),
            lambda cd, review: seen.append(review) or ("ok", "Verein"), PLACES, [], TODAY)
    assert "RRC Linz e.V." in seen[0].clubs[0] and "RRC Linz" not in seen[0].excerpt


@pytest.mark.parametrize("body,kind", [("West Coast Swing. © 2026 RRC Linz e.V.", "club"), ("West Coast Swing im Saal des TSC Wels e.V.", "community")])
def test_a_page_that_calls_itself_a_club_is_listed_as_one(body, kind):
    http = client({"https://neu.example/": page(title="RRC Linz", body=body)})
    assert d.site_candidate(http, "https://neu.example/", PLACES, "Test", region="Linz").site_kind == kind
