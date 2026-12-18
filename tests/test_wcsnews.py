from datetime import date, datetime, timezone

from wcsnews.community import load_sites, update_status
from wcsnews.edition import EditionStore, select
from wcsnews.feeds import parse_feed, plain_text
from wcsnews.model import Edition, Item
from wcsnews.site import build_site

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


def test_select_drops_seen_old_duplicate_and_caps_per_source():
    today = date(2026, 12, 18)
    now = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
    cands = [item(f"https://e/{n}", published=f"2026-12-1{n}T10:00:00+00:00") for n in range(1, 8)]
    cands += [item("https://e/old", published="2026-12-01T10:00:00+00:00"), cands[0]]
    chosen = select(cands, {"https://e/7"}, today, now=now)
    urls = [i.url for i in chosen]
    assert "https://e/old" not in urls and "https://e/7" not in urls
    assert len(urls) == 4 and len(set(urls)) == 4  # MAX_PER_SOURCE
    assert urls[0] == "https://e/6"  # neueste zuerst


def test_store_roundtrip(tmp_path):
    store = EditionStore(tmp_path)
    store.save(Edition(date(2026, 12, 18), [item("https://e/1")]))
    assert store.exists(date(2026, 12, 18))
    assert store.seen_urls() == {"https://e/1"}


def test_status_remembers_first_failure_day():
    first = update_status({}, {"https://a/": False}, date(2026, 12, 1))
    later = update_status(first, {"https://a/": False}, date(2026, 12, 5))
    assert later["https://a/"]["down_since"] == "2026-12-01"
    assert update_status(later, {"https://a/": True}, date(2026, 12, 6))["https://a/"]["down_since"] is None


def test_site_escapes_foreign_text_and_writes_pages(tmp_path):
    evil = Item(url="https://e/1", title="<script>x</script>", source="S", kind="news",
                published="2026-12-17T10:00:00+00:00")  # fmt: skip
    editions = [Edition(date(2026, 12, 18), [evil])]
    sites = [{"name": "A", "url": "https://a/", "region": "R", "kind": "community", "description": "d"}]
    build_site(editions, sites, {"https://a/": {"down_since": "2026-12-10"}}, [], tmp_path / "out")
    page = (tmp_path / "out" / "index.html").read_text()
    assert "<script>x" not in page and "&lt;script&gt;" in page
    assert (tmp_path / "out" / "2026-12-18" / "index.html").exists()
    assert "seit 2026-12-10" in (tmp_path / "out" / "community" / "index.html").read_text()
    assert (tmp_path / "out" / "feed.xml").exists()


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

    events = parse_ical(ICS, source="S", region="R", event_url="https://s/#event={uid}")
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
    build_site([], [], {}, [event], tmp_path / "out")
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
    events = parse_ical(ics, source="S", region="R", event_url="https://s/", today=date(2026, 12, 18))
    assert [e.day for e in events] == ["2026-12-18", "2026-12-20", "2026-12-27", "2027-01-01", "2027-01-03"]
    assert {e.time for e in events} == {"20:00"}


def test_yearly_timezone_rule_is_not_an_event():
    from wcsnews.ical import parse_ical

    ics = "BEGIN:VCALENDAR\nBEGIN:VTIMEZONE\nBEGIN:DAYLIGHT\nDTSTART:19700329T020000\nRRULE:FREQ=YEARLY\nEND:DAYLIGHT\nEND:VTIMEZONE\nEND:VCALENDAR\n"
    assert parse_ical(ics, source="S", region="R", event_url="x", today=date(2026, 12, 18)) == []
