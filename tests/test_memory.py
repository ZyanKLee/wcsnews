import json
from datetime import date, timedelta

from tests.test_candidates import FakeGitHub, TODAY, cand, data  # noqa: F401
from wcsnews import candidates as c
from wcsnews.actors import Actors
from wcsnews.memory import Memory

BEFORE = TODAY - timedelta(days=9)


def test_silence_counts_from_the_first_day_and_ends_with_an_answer(data):
    memory, (a, b, *_) = Memory(data), Actors(data).pages()
    memory.record([(a, False), (b, False)], BEFORE)
    memory.record([(a, False)], TODAY)
    assert memory.silent_since(a) == memory.silent_since(b) == BEFORE.isoformat()
    memory.record([(a, True)], TODAY)
    assert memory.silent_since(a) == "" and memory.silent_since(b)
    memory.record([(b, True)], TODAY)
    assert json.loads((data / "status.json").read_text()) == {}


def test_a_new_url_starts_from_zero_and_removed_addresses_are_forgotten(data):
    memory, page = Memory(data), next(p for p in Actors(data).pages() if p["actor"] == "wcs-ortenau")
    memory.record([(page, False)], BEFORE)
    assert memory.silent_since({**page, "url": "https://neu.example/"}) == ""
    Actors(data).remove_address("wcs-ortenau", page["address"])
    memory.record([], TODAY)
    assert "wcs-ortenau" not in json.loads((data / "status.json").read_text())


def test_card_shows_what_was_rejected_before_at_the_same_actor(data):
    find = cand(name="Swingtzerland", actor="swingtzerland")
    c.add_rejected(data, find, "kommerziell", date(2026, 12, 1))
    [entry] = Memory(data).rejections("swingtzerland")
    assert entry["id"] == "neu.example.org/blog"
    gh = FakeGitHub()
    c.propose(gh, data, cand(name="Swingtzerland", url="https://anders.example.org/feed"))
    assert "Schon abgelehnt" in gh.issues[0]["body"] and "https://neu.example.org/blog/ (kommerziell)" in gh.issues[0]["body"]
