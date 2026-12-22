import re
import httpx
import pytest
from pathlib import Path

from datetime import date, datetime, timezone

from wcsnews.community import load_sites, update_status
from wcsnews.feeds import RetryClient, TemporaryFailure, episode_links, parse_articles, parse_feed, plain_text, run_queue, slugify
from wcsnews.model import Item
from wcsnews.store import ItemStore, new_items
from wcsnews.event_types import load_event_types
from wcsnews.site import build_site

TYPES = load_event_types()

RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Neuer Termin</title><link>https://example.org/a</link>
<pubDate>Thu, 17 Dec 2026 10:00:00 +0000</pubDate>
<description>&lt;p&gt;Party am &lt;b&gt;Freitag&lt;/b&gt;&lt;/p&gt;</description><category>Events</category></item>
<item><title>Vorstand</title><link>https://example.org/b</link>
<pubDate>Thu, 17 Dec 2026 10:00:00 +0000</pubDate><category>Board</category></item>
<item><title>Ohne Datum</title><link>https://example.org/c</link></item>
<item><title>Böse</title><link>javascript:alert(1)</link><pubDate>Thu, 17 Dec 2026 10:00:00 +0000</pubDate></item>
</channel></rss>""".encode()

ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"
 xmlns:media="http://search.yahoo.com/mrss/" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
<entry><title>Lektion</title><link rel="alternate" href="https://www.youtube.com/watch?v=abcdefghijk"/>
<published>2026-12-16T09:00:00+00:00</published>
<media:group><media:thumbnail url="https://i.ytimg.com/x.jpg"/><media:description>lang</media:description></media:group>
</entry></feed>""".encode()


def item(url, source="S", published="2026-12-17T10:00:00+00:00", kind="news"):
    return Item(url=url, title="t", source=source, kind=kind, published=published)


def test_rss_filters_category_missing_date_and_bad_scheme():
    items = parse_feed(RSS, {"name": "X", "skip_categories": ["Board"]})
    assert [i.url for i in items] == ["https://example.org/a"]
    assert items[0].summary == "Party am Freitag"


def test_youtube_atom_becomes_video_without_summary():
    [video] = parse_feed(ATOM, {"name": "Y", "youtube": "UCx"})
    assert video.kind == "video" and video.summary == "" and video.thumbnail.startswith("https://")


def test_keywords_filter():
    assert parse_feed(RSS, {"name": "X", "keywords": ["swing"]}) == []


def test_plain_text_truncates():
    assert plain_text("<p>" + "wort " * 200 + "</p>").endswith("…")


def test_new_items_keeps_only_unknown_urls_and_stamps_found_day():
    known = [item("https://e/1")]
    candidates = [item("https://e/1"), item("https://e/2"), item("https://e/2"), item("https://e/3")]
    fresh = new_items(candidates, known, date(2026, 12, 18))
    assert [i.url for i in fresh] == ["https://e/2", "https://e/3"]
    assert {i.found for i in fresh} == {"2026-12-18"}
    ancient = item("https://e/ancient", published="2017-08-18T10:00:00+00:00")
    assert new_items([ancient], [], date(2026, 12, 18)) == []


def test_short_urls_are_recognised_without_request():
    from wcsnews.feeds import is_youtube_short

    assert is_youtube_short(None, "https://www.youtube.com/shorts/ErLzTZlORKM")


def test_store_roundtrip_sorts_newest_first(tmp_path):
    store = ItemStore(tmp_path / "items.json")
    assert store.load() == []
    store.save([item("https://e/old", published="2026-11-01T10:00:00+00:00"), item("https://e/new")])
    assert [i.url for i in store.load()] == ["https://e/new", "https://e/old"]


def test_status_remembers_first_failure_day():
    first = update_status({}, {"https://a/": False}, date(2026, 12, 1))
    later = update_status(first, {"https://a/": False}, date(2026, 12, 5))
    assert later["https://a/"]["down_since"] == "2026-12-01"
    assert update_status(later, {"https://a/": True}, date(2026, 12, 6))["https://a/"]["down_since"] is None


def test_site_escapes_foreign_text_and_writes_pages(tmp_path):
    evil = Item(url="https://e/1", title="<script>x</script>", source="S", kind="news",
                published="2026-12-17T10:00:00+00:00")  # fmt: skip
    older = item("https://e/0", published="2026-11-03T10:00:00+00:00")
    sites = [{"name": "A", "url": "https://a/", "region": "R", "kind": "community", "description": "d"}]
    video = item("https://e/v", kind="video")
    short = item("https://e/s", kind="short")
    build_site([older, evil, video, short], sites, [], tmp_path / "out")
    page = (tmp_path / "out" / "blogs" / "index.html").read_text()
    assert "<script>x" not in page and "&lt;script&gt;" in page
    assert page.index("Dezember 2026") < page.index("November 2026")  # neueste zuerst
    assert "antwortet" not in (tmp_path / "out" / "community" / "index.html").read_text()
    videos = (tmp_path / "out" / "index.html").read_text()
    assert "https://e/v" in videos and "https://e/s" in videos and "https://e/0" not in videos
    # Kachel und Titel führen zum selben Ziel, beide in neuem Tab; die Kachel bleibt für Hilfstechnik verborgen
    assert re.search(r'<a class="tile [^"]*" href="https://e/v" target="_blank" rel="noopener noreferrer" tabindex="-1" aria-hidden="true">', videos)
    assert videos.count('href="https://e/v"') == 2
    assert "https://e/v" not in page
    feed = (tmp_path / "out" / "feed.xml").read_text()
    assert feed.count("<entry>") == 4 and "&lt;script&gt;" in feed


def test_shipped_community_list_is_valid():
    assert load_sites("data/community.toml")


ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
UID:abc-1
SUMMARY:WCS Party\\, Stuttgart
DESCRIPTION:lang
 gezogen
LOCATION:Tanzloft\\, Stuttgart
DTSTART;TZID=Europe/Berlin:20261219T201500
END:VEVENT
BEGIN:VEVENT
UID:abc-2
SUMMARY:Ganztags
DTSTART;VALUE=DATE:20261220
URL:https://example.org/x
END:VEVENT
BEGIN:VEVENT
UID:abc-3
SUMMARY:UTC-Termin
DTSTART:20261221T190000Z
END:VEVENT
BEGIN:VEVENT
UID:old
SUMMARY:Vorbei
DTSTART:20251001T190000Z
END:VEVENT
END:VCALENDAR
"""


def test_ical_parsing_and_upcoming():
    from wcsnews.ical import parse_ical, upcoming

    events = parse_ical(ICS, source="S", region="R", event_url="https://s/#event={uid}", types=TYPES)
    assert len(events) == 4
    party = events[0]
    assert (party.title, party.day, party.time) == ("WCS Party, Stuttgart", "2026-12-19", "20:15")
    assert party.url == "https://s/#event=abc-1" and party.location == "Tanzloft, Stuttgart"
    assert events[1].time == "" and events[1].url == "https://example.org/x"
    assert events[2].time == "20:00"  # 19:00 UTC im Winter = 20:00 Ortszeit
    assert [e.title for e in upcoming(events, date(2026, 12, 18))] == [
        "WCS Party, Stuttgart", "Ganztags", "UTC-Termin"
    ]  # fmt: skip


def test_events_page_lists_events(tmp_path):
    from wcsnews.ical import Event

    event = Event("Party", "2026-12-19", "20:15", "Ort", "https://e/1", "S", "Stuttgart")
    build_site([], [], [event], tmp_path / "out")
    page = (tmp_path / "out" / "termine" / "index.html").read_text()
    assert "Samstag, 19. Dezember 2026" in page and "20:15" in page


def test_weekly_rule_expands_and_respects_exdate_until():
    from wcsnews.ical import parse_ical

    ics = """BEGIN:VCALENDAR
BEGIN:VEVENT
UID:w
SUMMARY:Practice
DTSTART;TZID=Europe/Berlin:20261218T200000
RRULE:FREQ=WEEKLY;BYDAY=FR,SU;UNTIL=20270103T000000Z
EXDATE;TZID=Europe/Berlin:20261225T200000
END:VEVENT
END:VCALENDAR
"""
    events = parse_ical(ics, source="S", region="R", event_url="https://s/", types=TYPES, today=date(2026, 12, 18))
    assert [e.day for e in events] == ["2026-12-18", "2026-12-20", "2026-12-27", "2027-01-01", "2027-01-03"]
    assert {e.time for e in events} == {"20:00"}


def test_yearly_timezone_rule_is_not_an_event():
    from wcsnews.ical import parse_ical

    ics = "BEGIN:VCALENDAR\nBEGIN:VTIMEZONE\nBEGIN:DAYLIGHT\nDTSTART:19700329T020000\nRRULE:FREQ=YEARLY\nEND:DAYLIGHT\nEND:VTIMEZONE\nEND:VCALENDAR\n"
    assert parse_ical(ics, source="S", region="R", event_url="x", types=TYPES, today=date(2026, 12, 18)) == []


def test_classify_prefers_category_then_title():
    classify = TYPES.classify
    assert classify("Hamburg Christmas Swing", "Pro-Event") == "festival"
    assert classify("Saturday Swing", "Party") == "party"
    assert classify("Workshops & Party in TS Joydance", "") == "workshop"
    assert classify("Open Level Workshop mit Jason", "") == "workshop"
    assert classify("WCS Party mit Schnupperkurs", "") == "party"
    assert classify("Kursstart West Coast Swing", "") == "unterricht"
    assert classify("WCS Stammtisch", "") == "stammtisch"
    assert classify("Tag der offenen Tür", "") == "sonstiges"
    assert classify("Party", "Unbekannte Kategorie") == "party"


def test_event_types_file_is_checked(tmp_path):
    import pytest

    from wcsnews.event_types import load_event_types

    bad = tmp_path / "t.toml"
    bad.write_text('[[type]]\nkey="party"\nlabel="P"\nemoji="x"\ncolor="#000000"\ndefinition="d"\n')
    with pytest.raises(ValueError):
        load_event_types(bad)  # "sonstiges" fehlt


def test_city_of_strips_postcode_brackets_and_districts():
    from wcsnews.geo import city_of

    assert city_of("Tanzschule X, Bornstr. 1, 38100 Braunschweig") == "Braunschweig"
    assert city_of("Saal, 21075 Hamburg-Harburg") == "Hamburg"
    assert city_of("Studio, Münster (Details über wcs-muenster.de)") == "Münster"
    assert city_of("Saal, 33014 Bad Driburg") == "Bad Driburg"
    assert city_of("Tanzloft Stuttgart") == ""


def test_geocoder_uses_cache_without_network(tmp_path):
    from wcsnews.geo import Geocoder

    cache = tmp_path / "geo.json"
    cache.write_text('{"Bremen": [53.08, 8.81], "Nirgendwo": null}')
    geocoder = Geocoder(cache, client=None)
    assert geocoder.locate("Bremen") == (53.08, 8.81)
    assert geocoder.locate("Nirgendwo") is None
    assert geocoder.locate("Unbekannt") is None  # ohne Client keine Abfrage


def test_events_page_has_filters_and_places(tmp_path):
    from wcsnews.ical import Event

    events = [
        Event("Party", "2026-12-19", "20:15", "Ort, Stuttgart", "https://e/1", "S", "Stuttgart",
              type="party", city="Stuttgart", lat=48.78, lon=9.18),
        Event("Stammtisch", "2026-12-20", "19:00", "Ort", "https://e/2", "S", "Stuttgart",
              type="stammtisch", city="Esslingen"),
    ]  # fmt: skip
    build_site([], [], events, tmp_path / "out")
    page = (tmp_path / "out" / "termine" / "index.html").read_text()
    assert 'data-type="party"' in page and 'data-city="Esslingen"' in page
    assert '<option value="Stuttgart">Stuttgart (1)</option>' in page
    assert '"Stuttgart": [48.78, 9.18]' in page and "Esslingen\": [" not in page
    assert 'data-type="workshop"' not in page  # nur Chips für vorhandene Arten
    assert (tmp_path / "out" / "events.js").exists()
    assert (tmp_path / "out" / "leaflet" / "leaflet.js").exists()


def ev(title, day, city, source, lat=None, lon=None, end_day=""):
    from wcsnews.ical import Event

    return Event(title, day, "", "", "https://e/", source, "", city=city, lat=lat, lon=lon,
                 end_day=end_day)  # fmt: skip


def test_merge_keeps_local_and_fills_only_uncovered_regions():
    from wcsnews.calendars import merge

    local = [ev("WCS Party", "2027-01-08", "Stuttgart", "Stuttgart", 48.78, 9.18)]
    fallback = [
        ev("Party Esslingen", "2027-01-09", "Esslingen", "FOMO", 48.74, 9.31),  # 10 km
        ev("Party Tübingen", "2027-01-09", "Tübingen", "FOMO", 48.52, 9.05),  # 31 km
        ev("Party München", "2027-01-09", "München", "FOMO", 48.14, 11.58),
        ev("Party Stuttgart", "2027-01-10", "Stuttgart", "FOMO"),  # ohne Koordinaten
        ev("Ort unbekannt", "2027-01-10", "Irgendwo", "FOMO"),
    ]
    titles = [e.title for e in merge(local, fallback, {"Stuttgart": 25})]
    assert titles == ["WCS Party", "Party Tübingen", "Party München", "Ort unbekannt"]
    titles = [e.title for e in merge(local, fallback, {"Stuttgart": 40})]
    assert "Party Tübingen" not in titles


def test_merge_drops_duplicates_from_later_sources():
    from wcsnews.calendars import merge

    fallback = [
        ev("Chaos Swing", "2027-01-22", "Dresden", "FOMO", 51.05, 13.74, "2027-01-24"),
        ev("Chaos Swing 2027", "2027-01-22", "Dresden", "Weekenders", 51.05, 13.74, "2027-01-24"),
        ev("Chaos Swing", "2027-02-22", "Dresden", "Weekenders", 51.05, 13.74),  # anderer Tag
    ]
    kept = merge([], fallback, {})
    assert [(e.source, e.day) for e in kept] == [("FOMO", "2027-01-22"), ("Weekenders", "2027-02-22")]
    # zwei lokale Kalender mit demselben Termin: der erste gewinnt
    local = [ev("Saturday Swing", "2027-01-09", "Bielefeld", "Hannover", 52.0, 8.5),
             ev("Saturday Swing Party", "2027-01-09", "Bielefeld", "NRW", 52.0, 8.5)]  # fmt: skip
    assert [e.source for e in merge(local, [], {})] == ["Hannover"]


def test_parse_fomo_filters_country_cancelled_and_overnight_parties():
    from wcsnews.calendars import parse_fomo

    def item(name, start, end, country="DE", **extra):
        return {"event_name": name, "event_type": "Social Party", "start_date": start,
                "end_date": end, "location_info": {"city": "Regensburg", "country": country,
                "address": "Str. 1, 93047 Regensburg, DE"}, "external_links": {}, **extra}  # fmt: skip

    feed = {"items": [
        item("Party", "2027-01-16T20:00:00", "2027-01-17T01:00:00"),
        item("Festival", "2027-02-09T00:00:00", "2027-02-14T00:00:00"),
        item("Abgesagt", "2027-01-16T20:00:00", "2027-01-16T23:00:00", is_cancelled=True),
        item("Wien", "2027-01-16T20:00:00", "2027-01-16T23:00:00", country="AT"),
    ]}  # fmt: skip
    events = parse_fomo(feed, "FOMO", TYPES, {"DE"})
    assert [(e.title, e.time, e.end_day, e.type) for e in events] == [
        ("Party", "20:00", "", "party"),
        ("Festival", "", "2027-02-14", "party"),  # Typ aus "Social Party"
    ]
    assert events[0].url == "https://fomo.dance/"


def test_parse_weekenders_spans_friday_to_sunday():
    from wcsnews.calendars import parse_weekenders

    data = {"events": [
        {"name": "Cozy Swing", "sunday": "2026-12-20", "country_code": "de",
         "location": {"address": "Viktoriastraße 3B, 86150 Augsburg, Deutschland"},
         "links": [{"url": "http://alt"}, {"url": "https://cozyswing.com/"}]},
        {"name": "Paris", "sunday": "2026-12-20", "country_code": "fr"},
    ]}  # fmt: skip
    [event] = parse_weekenders(data, "W", TYPES, {"DE"})
    assert (event.day, event.end_day, event.type) == ("2026-12-18", "2026-12-20", "festival")
    assert event.url == "https://cozyswing.com/"


def test_city_names_are_normalized():
    from wcsnews.geo import city_of, normalize_city

    assert city_of("Studio, Liebigstraße 9, Aachen, NRW, 52070, Germany") == "Aachen"
    assert city_of("Rust, Baden-Württemberg, Germany") == "Rust"
    assert city_of("Cologne, Germany") == "Köln"
    assert normalize_city("München-Ludwigsvorstadt-Isarvorstadt") == "München"
    assert normalize_city("Freiburg im Breisgau") == "Freiburg"
    assert normalize_city("Kirchheim bei München") == "Kirchheim bei München"


def test_shipped_calendars_are_valid():
    from wcsnews.calendars import load_calendars

    calendars = load_calendars("data/calendars.toml")
    assert {c["role"] for c in calendars} == {"local", "fallback"}


def test_feed_skip_urls():
    rss = RSS.replace(b"https://example.org/a", b"https://example.org/en/a")
    assert parse_feed(rss, {"name": "X", "skip_urls": ["/en/"], "skip_categories": ["Board"]}) == []


def test_advertising_is_filtered():
    from wcsnews.feeds import ADVERTISING

    for text in ["Get 10% off with code STEVEFITZ20", "Join my membership", "Unterstütze uns auf Patreon",
                 "Rabatt auf Tanzschuhe", "Book private lessons", "Online course now open"]:  # fmt: skip
        assert ADVERTISING.search(text), text
    for text in ["Dress code: casual", "Allstar Jack & Jill Finals", "Neuer Kurs-Termin? Nein: Party"]:
        assert not ADVERTISING.search(text), text


def test_youtube_entry_with_advertising_in_title_is_dropped():
    ad = ATOM.replace(b"<title>Lektion</title>", b"<title>Lektion mit Rabatt</title>")
    assert parse_feed(ad, {"name": "Y", "youtube": "UCx"}) == []


def test_courses_are_excluded_from_types():
    types = load_event_types(Path("data/event-types.toml"))
    assert types.excluded() == {"unterricht"}


def test_legal_pages_and_plausible(tmp_path):
    thumb = Item(url="https://e/v", title="V", source="S", kind="video",
                 published="2026-12-17T10:00:00+00:00", thumbnail="https://i.ytimg.com/x.jpg")  # fmt: skip
    script = "https://c.example/js/pa-abc.js"
    build_site([thumb], [], [], tmp_path / "a", plausible=script)
    build_site([thumb], [], [], tmp_path / "b")
    page = (tmp_path / "a" / "index.html").read_text()
    assert f'<script async src="{script}"></script>' in page and "plausible.init()" in page
    assert 'href="impressum/"' in page and 'href="datenschutz/"' in page
    assert "i.ytimg.com" not in page  # keine Bilder von fremden Servern
    assert "Phillip Stockmann" in (tmp_path / "a" / "impressum" / "index.html").read_text()
    assert "Plausible Analytics" in (tmp_path / "a" / "datenschutz" / "index.html").read_text()
    without = (tmp_path / "b" / "datenschutz" / "index.html").read_text()
    assert "Plausible" not in without and "plausible" not in (tmp_path / "b" / "index.html").read_text()


def test_austria_and_german_speaking_switzerland():
    from wcsnews.calendars import parse_fomo, without_cities
    from wcsnews.geo import city_of

    assert city_of("Studio, Mariahilfer Straße 1, 1060 Wien, Österreich") == "Wien"
    assert city_of("Halle, Pfingstweidstrasse 101, 8005 Zürich, Schweiz") == "Zürich"
    assert city_of("Saal, Hauptstraße 3, 6020 Innsbruck, Tirol, Austria") == "Innsbruck"

    def entry(name, city, country):
        return {"event_name": name, "event_type": "Festival", "start_date": "2026-12-20T20:00:00",
                "end_date": "2026-12-20T23:00:00", "location_info": {"city": city, "country": country},
                "external_links": {}}  # fmt: skip

    feed = {"items": [entry("Wien", "Wien", "AT"), entry("Zürich", "Zürich", "CH"),
                      entry("Genf", "Genève", "CH"), entry("Paris", "Paris", "FR"),
                      entry("Passion", "Basel", "CH")]}  # fmt: skip
    events = parse_fomo(feed, "F", load_event_types(Path("data/event-types.toml")), {"DE", "AT", "CH"})
    kept = without_cities(events, ["Genf", "Genève", "Sion"])
    assert [e.title for e in kept] == ["Wien", "Zürich", "Passion"]  # "Passion" enthält "sion"


def test_podcast_episode_without_link_uses_show_page():
    rss = b"""<?xml version="1.0"?><rss><channel><item><title>Folge 1</title>
    <guid>abc-123</guid><pubDate>Tue, 10 Nov 2026 18:06:34 +0000</pubDate>
    <description>Hallo</description></item></channel></rss>"""
    source = {"name": "P", "kind": "podcast", "episode_url": "https://example.org/show#{guid}"}
    [episode] = parse_feed(rss, source)
    assert episode.url == "https://example.org/show#abc-123" and episode.kind == "podcast"
    assert parse_feed(rss, {"name": "P", "kind": "podcast"}) == []  # ohne Vorlage keine Adresse


def test_podcast_episode_links_from_archive_page():
    page = '<a href="https://www.podcast.de/episode/709010515/4-episode-wsdc-event-vs-workshop-weekend">x</a>'
    links = episode_links(page)
    rss = b"""<?xml version="1.0"?><rss><channel><item><title>4. Episode - WSDC Event vs Workshop Weekend</title>
    <guid>g1</guid><pubDate>Tue, 10 Nov 2026 18:06:34 +0000</pubDate><description>Hallo</description></item>
    <item><title>Unbekannt</title><guid>g2</guid><pubDate>Tue, 10 Nov 2026 18:06:34 +0000</pubDate></item></channel></rss>"""
    source = {"name": "P", "kind": "podcast", "episode_url": "https://example.org/show#{guid}"}
    urls = [i.url for i in parse_feed(rss, source, links)]
    assert urls == [
        "https://www.podcast.de/episode/709010515/4-episode-wsdc-event-vs-workshop-weekend",
        "https://example.org/show#g2",
    ]
    assert slugify("Stärke, Köln & Co.!") == "staerke-koeln-co"


def test_ad_filter_checks_title_only():
    def rss(title, text):
        return f"""<?xml version="1.0"?><rss><channel><item><title>{title}</title><link>https://example.org/f</link>
        <pubDate>Tue, 10 Nov 2026 18:06:34 +0000</pubDate><description>{text}</description></item></channel></rss>""".encode()

    source = {"name": "P", "kind": "podcast"}
    assert len(parse_feed(rss("Folge", "Tickets mit 10 Euro Rabatt, Werbung"), source)) == 1
    assert parse_feed(rss("Jetzt 20% Rabatt auf Tickets", "Hallo"), source) == []


def test_parse_articles_from_page_without_feed():
    page = """<main><article><div><span>Mai 2026</span><span>·</span><span><svg><path d="M5 12h14"></path></svg> 6 Min</span></div>
    <h2 class="x">Mein erster WCS-Workshop – ein Erfahrungsbericht</h2><p class="y">Was passiert eigentlich?</p></article>
    <article><span>Märzz 2026</span><h2>Kaputt</h2></article></main>"""
    source = {"name": "Blog", "url": "https://example.org/blog", "kind": "news", "lang": "de"}
    [item] = parse_articles(page, source)
    assert item.url == "https://example.org/blog#mein-erster-wcs-workshop-ein-erfahrungsbericht"
    assert item.published.startswith("2026-05-01") and item.summary == "Was passiert eigentlich?"


def _retry_client(answers, waits):
    calls = iter(answers)

    def handler(request):
        answer = next(calls)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer[0], headers=answer[1] if len(answer) > 1 else {}, text="x")

    client = RetryClient(transport=httpx.MockTransport(handler))
    client.sleep = waits.append
    return client


def test_retry_after_429_waits_and_tries_again():
    waits = []
    client = _retry_client([(429,), (200,)], waits)
    assert client.get("https://example.org/").status_code == 200
    assert waits == [5]


def test_retry_respects_retry_after_and_gives_up_after_three_tries():
    waits = []
    client = _retry_client([(429, {"Retry-After": "7"}), (429, {"Retry-After": "999"}), (429,)], waits)
    assert client.get("https://example.org/").status_code == 429
    assert waits == [7, 30]  # Retry-After gilt, höchstens 30 Sekunden


def test_retry_after_connection_error_and_no_retry_for_404():
    waits = []
    client = _retry_client([httpx.ConnectError("weg"), (200,)], waits)
    assert client.get("https://example.org/").status_code == 200 and waits == [5]
    waits = []
    assert _retry_client([(404,)], waits).get("https://example.org/").status_code == 404 and waits == []
    waits = []
    client = _retry_client([httpx.ConnectError("a"), httpx.ConnectError("b"), httpx.ConnectError("c")], waits)
    with pytest.raises(httpx.ConnectError):
        client.get("https://example.org/")
    assert waits == [5, 15]


def test_defer_client_raises_instead_of_waiting():
    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "7"})

    client = RetryClient(transport=httpx.MockTransport(handler), defer=True)
    client.sleep = lambda s: pytest.fail("darf nicht warten")
    with pytest.raises(TemporaryFailure) as caught:
        client.get("https://example.org/")
    assert caught.value.retry_after == 7


def _fake_time():
    now = [0.0]
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        now[0] += seconds

    return (lambda: now[0]), sleep, waits


def test_queue_puts_failed_item_at_the_end_and_works_on_others_first():
    clock, sleep, waits = _fake_time()
    order, failed_once = [], []

    def work(item):
        order.append(item)
        if item == "a" and not failed_once:
            failed_once.append(1)
            raise TemporaryFailure("HTTP 429")
        return item.upper()

    outcomes = run_queue(["a", "b", "c"], work, sleep=sleep, clock=clock)
    assert order == ["a", "b", "c", "a"]  # a kommt erst nach b und c noch einmal dran
    assert outcomes == [("A", None), ("B", None), ("C", None)]
    assert waits == [5]  # nur gewartet, weil sonst nichts mehr anstand


def test_queue_gives_up_after_three_tries_and_keeps_other_errors():
    clock, sleep, waits = _fake_time()

    def work(item):
        if item == "weg":
            raise TemporaryFailure("HTTP 503")
        if item == "kaputt":
            raise ValueError("kaputt")
        return item

    outcomes = run_queue(["weg", "kaputt", "gut"], work, sleep=sleep, clock=clock)
    assert outcomes[2] == ("gut", None)
    assert isinstance(outcomes[0][1], TemporaryFailure) and isinstance(outcomes[1][1], ValueError)
    assert waits == [5, 15]


def test_community_submenu_links_exactly_to_the_sections_shown(tmp_path):
    import re

    kinds = ["club", "community", "dancer"]
    sites = [{"name": k, "url": f"https://{k}/", "region": "R", "kind": k, "description": "d"} for k in kinds]
    build_site([], sites, [], tmp_path / "out")
    html = (tmp_path / "out" / "community" / "index.html").read_text()
    menu = re.findall(r'href="#(\w+)">([^<]+)<', html.split('class="subnav"')[1].split("</nav>")[0])
    assert menu == [("community", "Gruppen &amp; Stammtische"), ("club", "Vereine"), ("dancer", "Tanzende")]
    assert re.findall(r'<section id="(\w+)">', html) == [k for k, _ in menu]
