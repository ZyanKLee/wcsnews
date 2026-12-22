import json

import pytest

from tests.test_candidates import FakeGit, FakeGitHub, TODAY, cand, data, issue_for  # noqa: F401
from tests.test_discover import UC, client, page, rss, tmp_sites, write_events
from tests.test_review import FakeReviser, comment_event, fake_run
from wcsnews import candidates as c
from wcsnews import discover as d
from wcsnews.copilot import Copilot

INSTA = "https://www.instagram.com/annamuster.wcs/"


def dancer(**kw):
    return cand(**{"kind": "community", "site_kind": "dancer", "name": "Anna Muster", "url": INSTA, "region": "Überregional", **kw})


@pytest.mark.parametrize("name,ids", [
    ("Philipp & Ekaterina Wolff (Instagram)", {"person:philipp-wolff", "person:ekaterina-wolff"}),
    ("Lea Hörner", {"person:lea-horner"}), ("Raphaël Pile", {"person:raphael-pile"}),
    ("Jo Alt und Mia Neu", {"person:jo-alt", "person:mia-neu"})])
def test_person_ids(name, ids):
    assert c.person_ids(name) == ids


def test_listed_and_rejected_people_are_known(data):
    assert "person:ekaterina-wolff" in c.known_identities(data)
    c.add_rejected(data, dancer(url=""), "nein", TODAY)
    assert "person:anna-muster" in c.known_identities(data)


def test_copilot_names_must_stand_in_the_text():
    people = [{"name": "Anna Muster", "source": 9, "role": "teacher"}, {"name": "Erfunden Person"}, {"name": "Anna"}, {"name": "Anna Muster"}, "x"]
    texts = ["Workshop mit Anna Muster", "Party", "Anna  Muster legt auf"]  # eine Nummer des Modells zählt nicht
    assert Copilot(fake_run(json.dumps({"people": people}))).people(texts) == [("Anna Muster", 0, "teacher"), ("Anna Muster", 2, "teacher")]


def world(data, links="", routes=None):
    tmp_sites(data, "https://wcs-start.example/")
    write_events(data, [("Workshop mit Anna Muster", "https://fest.example/x", "Linz", "workshop")])
    return client({"https://wcs-start.example/": page(title="Start"), "https://fest.example/x": page(links=links), **(routes or {})})


def names(*found):
    return lambda texts: [(n, next(i for i, t in enumerate(texts) if n in t), "teacher") for n in found]


def test_profile_comes_from_a_link_that_carries_the_name(data):
    links = f'<a href="https://www.instagram.com/festival/">Fest</a><a href="{INSTA}?hl=de">Insta</a>'
    [found] = d.from_people(world(data, links), data, names("Anna Muster"))
    assert (found.url, found.site_kind, found.region) == (INSTA, "dancer", "Überregional")
    assert "Workshop mit Anna Muster" in found.facts["Fundort"] and found.description.startswith("Unterrichtet")


@pytest.mark.parametrize("title,posts,hit", [("Anna Muster", "West Coast Swing {i}", True), ("Anna Muster", "Kochen {i}", False),
                                             ("Anna Meier", "West Coast Swing {i}", False)])
def test_youtube_needs_the_exact_name_and_the_dance(data, title, posts, hit):
    channel = f"https://www.youtube.com/channel/{UC}"
    routes = {"https://www.youtube.com/results": f'"channelRenderer":{{"channelId":"{UC}"'.encode(),
              channel: f'<meta property="og:title" content="{title}">'.encode(),
              "https://www.youtube.com/feeds/": rss(title=posts)}
    [found] = d.from_people(world(data, routes=routes), data, names("Anna Muster"))
    assert found.url == (channel if hit else "")


def test_card_without_profile_asks_for_it_and_ok_waits_for_it(data):
    [found] = d.from_people(world(data), data, names("Anna Muster"))
    gh = FakeGitHub()
    assert c.propose(gh, data, found).status == "issue"
    body = gh.issues[0]["body"]
    assert gh.issues[0]["title"] == "Tanzende: Anna Muster" and "fehlt noch" in body and "google.com/search" in body
    gh, _ = comment_event(issue_for(c.read_marker(body)), "ok", None, data)
    assert [x[0] for x in gh.log] == ["comment"] and "Es fehlt noch die Adresse" in gh.log[0][2]
    probe = d.Probe(client({}), data)  # Instagram antwortet Programmen nicht, die Adresse gilt trotzdem
    gh, _ = comment_event(issue_for(c.read_marker(body)), f"Profil ist {INSTA}", FakeReviser({"url": INSTA}), data, probe=probe)
    new = c.read_marker(gh.updated[0][2])
    assert new.url == INSTA and "check = false" in c.entry_block(new)[1]
    gh, _ = comment_event(issue_for(new), "ok", None, data, probe=probe)
    assert "pr" in [x[0] for x in gh.log]
    c.check_data(data)


def test_run_keeps_places_for_people_and_media(data):
    write_events(data, [(f"Abend {n}", f"https://wcs{n}.example/e", "Linz", "party") for n in range(6)]
                 + [(f"Workshop mit {n}", "https://fest.example/x", "Linz", "party") for n in ("Anna Muster", "Bernd Beispiel", "Cora Dritte")])
    routes = {f"https://wcs{n}.example/": page(title=f"wcs{n}", body="West Coast Swing in Linz, Österreich") for n in range(6)}
    gh = FakeGitHub()
    log = d.run(gh, FakeGit(), data, client(routes), None, TODAY, names("Anna Muster", "Bernd Beispiel", "Cora Dritte"))
    titles = [i["title"].split(":")[0] for i in gh.issues]
    assert titles == ["Tanzende"] * 2 + ["Community-Seite"] * 2 and "4 Issues" in log[-1]  # einer bleibt den Medien


def test_unavailable_model_leaves_the_other_ways_running(data, capsys):
    def down(texts):
        raise c.ReviewerUnavailable("weg")

    assert list(d.persons(world(data), data, down)) == []
    assert [p.name for p in d.persons(world(data, routes=sugarpush()), data, down)] == ["Jérôme Speck", "Anna Muster"]
    assert "Tanzende aus Ankündigungen warten" in capsys.readouterr().out


def sugarpush():
    """Verzeichnis mit einem Profi aus Köln, Anna Muster ohne Ort und einem aus Frankreich."""
    def pro(home, tagline, *sources):
        return {"homeBase": home, "taglineDe": tagline, "bioDe": f"Langer Text zu {tagline}", "sources": list(sources), "wsdcDivision": "All-Star"}

    profiles = {"jerome-speck": pro("Köln, Deutschland", "Tanzlehrer", "https://school.example/", "https://www.jeromespeck.example/"),
                "anna-muster": pro("Deutschland", "Trainerin"), "jean-loin": pro("Frankreich", "Trainer")}
    return {f"{d.SUGARPUSH}/data/pro-profiles.json": json.dumps({"profiles": profiles}).encode(),
            f"{d.SUGARPUSH}/de/pros/jerome-speck/": page(title="Jérôme Speck – Workshops | Sugar Push"),
            f"{d.SUGARPUSH}/de/pros/anna-muster/": page(title="Anna Muster – Workshops | Sugar Push"),
            f"{d.SUGARPUSH}/de/pros/jean-loin/": page(title="Jean Loin – Workshops | Sugar Push")}


def test_directory_adds_dach_pros_and_enriches_announced_people(data):
    http = world(data, routes=sugarpush())
    anna, jerome = d.from_people(http, data, names("Anna Muster"))
    assert (anna.name, anna.region, anna.description) == ("Anna Muster", "Überregional", "Trainerin")
    assert "Workshop mit Anna Muster" in anna.facts["Fundort"] and "sugarpush.dance" in anna.facts["Fundort"]
    assert anna.sources == [f"{d.SUGARPUSH}/de/pros/anna-muster/", "https://fest.example/x"]
    assert (jerome.region, jerome.url) == ("Köln", "https://www.jeromespeck.example/") and jerome.note == ""
    assert not any("jean-loin" in u for u in http.calls)


def test_directory_text_feeds_the_description(data):
    from wcsnews.describing import material
    [text] = material(world(data, routes=sugarpush()), dancer(sources=[f"{d.SUGARPUSH}/de/pros/jerome-speck/"]))
    assert "Köln, Deutschland" in text and "Langer Text zu Tanzlehrer" in text and "WSDC-Division: All-Star" in text


@pytest.mark.parametrize("body", [b"<html>", b"[]", b'{"profiles": [1]}', b'{"profiles": {"x": 3}}'])
def test_broken_directory_counts_as_empty(data, body):
    assert d.directory(world(data, routes={f"{d.SUGARPUSH}/data/pro-profiles.json": body})) == {}
