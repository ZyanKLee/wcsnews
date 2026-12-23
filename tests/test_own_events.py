import json
from datetime import date
from pathlib import Path

import pytest

from tests.test_candidates import cand, data, issue_for  # noqa: F401
from tests.test_discover import client, page
from tests.test_review import FakeReviser, comment_event
from wcsnews import candidates as c
from wcsnews.calendars import merge
from wcsnews.discover import Probe
from wcsnews.event_types import load_event_types
from wcsnews.ical import Event
from wcsnews.own_events import SOURCE, load_own_events

TODAY = date(2026, 12, 22)
TYPES = load_event_types(Path(__file__).parent.parent / "data" / "event-types.toml")
GOOD = {"SUMMARY": "Chaos Weekender", "DTSTART;VALUE=DATE": "20270122", "DTEND;VALUE=DATE": "20270125",
        "LOCATION": "Saal\\, Weg 1\\, 01156 Dresden", "URL": "https://chaos.example/", "CATEGORIES": "festival"}


def ics(tmp_path, *entries):
    body = "".join("BEGIN:VEVENT\n" + "".join(f"{k}:{v}\n" for k, v in e.items() if v is not None) + "END:VEVENT\n" for e in entries)
    path = tmp_path / "termine.ics"
    path.write_text(f"BEGIN:VCALENDAR\nVERSION:2.0\n{body}END:VCALENDAR\n", encoding="utf-8")
    return path


def test_own_events_with_span_time_and_party_past_midnight(tmp_path):
    party = {"SUMMARY": "WCS Party", "DTSTART": "20270205T200000", "DTEND": "20270206T020000",
             "LOCATION": "Saal\\, 01156 Dresden", "URL": "https://p.example/"}
    fest, night = load_own_events(ics(tmp_path, GOOD, party), TYPES, TODAY)
    assert (fest.day, fest.end_day, fest.type, fest.time) == ("2027-01-22", "2027-01-24", "festival", "")
    assert (night.day, night.end_day, night.time, night.type) == ("2027-02-05", "", "20:00", "party")


@pytest.mark.parametrize("change,says", [
    ({"URL": None}, "es fehlt URL"), ({"URL": "http://x.example"}, "https"), ({"LOCATION": "Dresden"}, "Stadt"),
    ({"DTSTART;VALUE=DATE": "22.01.2027"}, "DTSTART"), ({"DTEND;VALUE=DATE": "20270121"}, "DTEND"),
    ({"RRULE": "FREQ=MONTHLY"}, "RRULE"), ({"CATEGORIES": "kurs"}, "Kurs")])
def test_mistakes_are_named_with_number_and_title(tmp_path, change, says):
    with pytest.raises(ValueError, match="2. Termin") as error:
        load_own_events(ics(tmp_path, GOOD, {**GOOD, **change}), TYPES, TODAY)
    assert says in str(error.value) and "Chaos Weekender" in str(error.value)


def test_broken_frame_is_refused_and_missing_file_is_fine(tmp_path):
    path = ics(tmp_path, GOOD)
    path.write_text(path.read_text().replace("END:VEVENT\n", ""))
    with pytest.raises(ValueError, match="END:VEVENT"):
        load_own_events(path, TYPES, TODAY)
    assert load_own_events(tmp_path / "keine.ics", TYPES, TODAY) == []


def test_own_event_beats_its_double_but_covers_no_region():
    def event(title, source, day="2027-01-22"):
        return Event(title=title, day=day, time="", location="", url="https://x/", source=source, region="", city="Dresden", lat=51.0, lon=13.7)

    own = [event("Chaos Swing Dresden", SOURCE)]
    others = [event("Chaos Swing", "FOMO.dance"), event("WCS Party", "FOMO.dance", "2027-01-29")]
    assert [(e.title, e.source) for e in merge([], others, {}, own)] == [("Chaos Swing Dresden", SOURCE), ("WCS Party", "FOMO.dance")]


def probe(tmp_path, routes, events=()):
    (tmp_path / "events.json").write_text(json.dumps({"events": list(events)}), encoding="utf-8")
    return Probe(client(routes), tmp_path)


def test_a_website_does_not_become_a_calendar(data):
    seite = {"https://chaos.example/": page(body="Workshops")}
    fund = cand(kind="community", name="Chaos", url="https://chaos.example/", region="Dresden")
    gh, _ = comment_event(issue_for(fund), "gehört in die Termine", FakeReviser({"kind": "calendar"}), data, probe=probe(data, seite))
    assert gh.updated == [] and "kein Kalender (iCal)" in gh.log[0][2] and "termine.ics" in gh.log[0][2]
    broken = cand(kind="calendar", name="Chaos", url="https://chaos.example/", region="Dresden")
    gh, _ = comment_event(issue_for(broken), "ok", None, data, probe=probe(data, seite))
    assert [x[0] for x in gh.log] == ["comment"] and "keinen Pull Request" in gh.log[0][2]
    real = {"https://chaos.example/": b"BEGIN:VCALENDAR\nEND:VCALENDAR"}
    gh, _ = comment_event(issue_for(broken), "ok", None, data, probe=probe(data, real))
    assert "pr" in [x[0] for x in gh.log]


def test_a_question_is_answered_with_what_is_known(data):
    links = '<a href="webcal://chaos.example/t.ics">Kalender</a><a href="https://www.youtube.com/@chaos">Videos</a>'
    known = {"title": "Chaos @Swing", "day": "2027-01-22", "url": "https://www.chaos.example/x", "source": "FOMO.dance"}
    fund = cand(kind="community", name="Chaos", url="https://chaos.example/", region="Dresden")
    gh, _ = comment_event(issue_for(fund), "ist das Event schon da?", FakeReviser({}), data,
                          probe=probe(data, {"https://chaos.example/": page(body="Hallo", links=links)}, [known]))
    text = gh.log[0][2]
    assert "22.01.2027, über FOMO.dance" in text and "https://chaos.example/t.ics" in text and "https://www.youtube.com/@chaos" in text and "Chaos @\u200bSwing" in text
    assert "Feed: auf der Startseite nicht verlinkt" in text and c.HINT in text


def test_unreadable_new_address_is_refused(data):
    fund = cand(kind="community", name="Chaos", url="https://chaos.example/", region="Dresden")
    gh, _ = comment_event(issue_for(fund), "nimm den Feed", FakeReviser({"feed": "https://chaos.example/feed"}), data,
                          probe=probe(data, {}))
    assert gh.updated == [] and "nicht lesen" in gh.log[0][2]
