import json

import pytest

from tests.test_candidates import FakeGit, FakeGitHub, TODAY, cand, data, issue_for  # noqa: F401
from tests.test_discover import UC, client, page, rss, tmp_sites, write_events
from tests.test_review import FakeReviser, comment_event, fake_run
from wcsnews import candidates as c
from wcsnews import discover as d
from wcsnews.actors import Actors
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
    assert new.url == INSTA and 'type = "profile"' in c.entry_block(new)[1]
    gh, _ = comment_event(issue_for(new), "ok", None, data, probe=probe)
    assert "pr" in [x[0] for x in gh.log]
    c.check_data(data)


def test_run_keeps_places_for_people_and_media(data):
    write_events(data, [(f"Abend {n}", f"https://wcs{n}.example/e", "Linz", "party") for n in range(6)]
                 + [(f"Workshop mit {n}", "https://fest.example/x", "Linz", "party") for n in ("Anna Muster", "Bernd Beispiel", "Cora Dritte")])
    routes = {f"https://wcs{n}.example/": page(title=f"wcs{n}", body="West Coast Swing in Linz, Österreich") for n in range(6)}
    routes["https://fest.example/x"] = page(links=ICON.format("annamuster") + ICON.format("berndbeispiel") + ICON.format("coradritte"))
    gh = FakeGitHub()
    log = d.run(gh, FakeGit(), data, client(routes), None, TODAY, names("Anna Muster", "Bernd Beispiel", "Cora Dritte"))
    titles = [i["title"].split(":")[0] for i in gh.issues]
    assert titles == ["Tanzende"] * 2 + ["Community-Seite"] * 2 and "4 Issues" in log[-1]  # einer bleibt den Medien


def test_unavailable_model_leaves_the_other_ways_running(data, capsys):
    def down(texts):
        raise c.ReviewerUnavailable("weg")

    assert list(d.persons(world(data), data, down)) == []
    assert [p.name for p in d.persons(world(data, routes=sugarpush()), data, down)] == ["Jérôme Speck", "Anna Muster"]  # ohne Profil zuletzt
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
    jerome, anna = d.from_people(http, data, names("Anna Muster"))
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


FEST = "https://swingfest.example"


def festival(data, staff, home='<a href="/staff/">Staff</a>'):
    write_events(data, [("Workshop mit Anna Muster", "https://fest.example/x", "Linz", "workshop"), ("Swing Fest", f"{FEST}/2027", "Linz", "festival")])
    return client({f"{FEST}/staff/": page(body=staff), f"{FEST}/": page(links=home), "https://fest.example/x": page()})


ICON = '<a href="https://www.instagram.com/{0}/?hl=de"><svg></svg></a>'


def test_staff_page_with_name_in_the_handle_gives_the_profile(data):
    http = festival(data, "<h3>Bernd Beispiel</h3>" + ICON.format("berndb") + "<h3>Anna Muster</h3>" + ICON.format("annamuster.wcs"))
    [found] = d.from_people(http, data, names("Anna Muster"))
    assert found.url == INSTA and found.note == "" and "Mögliche Profile" not in found.facts


def test_icon_after_the_name_is_only_a_possible_profile(data):
    staff = "<h3>Bernd Beispiel, Tanzlehrer aus Wien</h3>" + ICON.format("berndb") + "<h3>Anna Muster unterrichtet seit Jahren</h3>" \
        + '<a href="https://www.youtube.com/@amdance"></a>' + ICON.format("am_dance") + "<h3>Cora Dritte, Judge aus Linz</h3>" + ICON.format("cora")
    [found] = d.from_people(festival(data, staff), data, names("Anna Muster"))
    assert found.url == "" and "möglich" in found.note and "Profil ist https://" in found.note
    assert found.facts["Mögliche Profile"] == ("https://www.youtube.com/@amdance (von swingfest.example) · "
                                               "https://www.instagram.com/am_dance/ (von swingfest.example)")


def test_account_of_the_festival_is_not_a_possible_profile(data):
    fest = ICON.format("swingfest")
    [found] = d.from_people(festival(data, "<h3>Anna Muster unterrichtet seit Jahren</h3>" + fest, '<a href="/staff/">Staff</a>' + fest), data, names("Anna Muster"))
    assert "Mögliche Profile" not in found.facts


def test_own_website_is_the_profile_and_its_links_are_possible(data):
    http = world(data, '<a href="https://www.anna-muster.example/">Website</a>',
                 {"https://www.anna-muster.example/kontakt": page(body=ICON.format("dancing_anna")),
                  "https://www.anna-muster.example/": page(links='<a href="/kontakt">Kontakt</a>')})
    [found] = d.from_people(http, data, names("Anna Muster"))
    assert found.url == "https://www.anna-muster.example/" and "dancing_anna" in found.facts["Mögliche Profile"]


@pytest.mark.parametrize("href", ["https://www.instagram.com/p/abc/", "https://www.instagram.com/reel/abc", "https://www.instagram.com/", "https://x.example/annamuster"])
def test_posts_and_other_hosts_are_no_profiles(href):
    assert d.profile_url(href) == ""


def test_names_from_the_directory_are_found_in_announcements_without_the_model(data):
    http = world(data, routes=sugarpush())
    _, anna = d.from_people(http, data, None)
    assert "Workshop mit Anna Muster" in anna.facts["Fundort"] and "https://fest.example/x" in anna.sources


def test_people_are_not_judged_by_the_rules_for_groups():
    def judge(*_):
        raise AssertionError("über Personen urteilt der Inhaber")

    from wcsnews.review import check
    http = client({"https://anna-muster.example/": page(body="Tanzschule, Kurse ab 20 €")})
    found = dancer(url="https://anna-muster.example/")
    assert check(found, http, judge, set(), [], TODAY).verdict == "ok"
    assert check(found, http, judge, set(), ["anna-muster.example"], TODAY).verdict == "reject"


def test_copilot_reads_names_in_small_batches(capsys):
    run = fake_run(json.dumps({"people": [{"name": "Anna Muster"}, {"name": "Nicht Da"}]}))
    Copilot(run).people(["Workshop mit Anna Muster"] * 50 + ["Team " * 100])
    out = capsys.readouterr().out
    assert len(run.calls) == 3 and "2 Personen: Anna Muster, Nicht Da" in out and "übergangen: Nicht Da" in out


def test_music_topic_channels_are_no_candidates():
    assert d.youtube_candidate(client({"https://www.youtube.com/": page(title="x", desc="y") + b'<meta property="og:title" content="Trap Beats - Topic">'}),
                               f"https://www.youtube.com/channel/{UC}", "x") is None


def test_link_after_a_list_of_people_belongs_to_the_festival(data):
    crew = ("Anna Muster", "Bernd Beispiel", "Cora Dritte")
    http = festival(data, f"<p>Mit {', '.join(crew)}</p>" + ICON.format("swingfest"))
    write_events(data, [("Workshop mit " + ", ".join(crew), "https://fest.example/x", "Linz", "workshop"), ("Swing Fest", f"{FEST}/2027", "Linz", "festival")])
    assert not any("Mögliche Profile" in f.facts for f in d.from_people(http, data, names(*crew)))


def crew_world(data, *crew, profiles=()):
    """Alle werden angekündigt, wer in profiles steht, ist auf der Staff-Seite mit eigenem Namen verlinkt."""
    staff = "".join(f"<h3>{n}</h3>" + ICON.format(n.lower().replace(" ", "")) for n in profiles)
    http = festival(data, staff)
    write_events(data, [(f"Workshop mit {n}", "https://fest.example/x", "Linz", "workshop") for n in crew] + [("Swing Fest", f"{FEST}/2027", "Linz", "festival")])
    return http


CREW = ("Anna Muster", "Bernd Beispiel", "Cora Dritte", "Dora Vierte", "Emil Fuenfte")


def test_people_with_profile_come_first(data):
    http = crew_world(data, *CREW[:3], profiles=["Cora Dritte"])
    assert [p.name for p in d.from_people(http, data, names(*CREW[:3]))] == ["Cora Dritte", "Anna Muster", "Bernd Beispiel"]


def test_open_cards_without_profile_do_not_block_people_with_one(data):
    http = crew_world(data, *CREW, profiles=CREW[2:4])
    gh = FakeGitHub([issue_for(dancer(name=n, url=""), number=k) | {"title": f"Tanzende: {n}"} for k, n in enumerate(CREW[:2], 1)])
    log = d.run(gh, FakeGit(), data, http, None, TODAY, names(*CREW))
    assert [i["title"] for i in gh.issues][2:] == ["Tanzende: Cora Dritte", "Tanzende: Dora Vierte"]
    assert "davon 2 für Tanzende" in log[-1]


def test_only_one_new_card_without_profile_at_a_time(data):
    gh = FakeGitHub()
    log = d.run(gh, FakeGit(), data, crew_world(data, *CREW[:3]), None, TODAY, names(*CREW[:3]))
    assert [i["title"] for i in gh.issues if i["title"].startswith("Tanzende")] == ["Tanzende: Anna Muster"]
    assert sum("Zurückgestellt" in line for line in log) == 2
    again = d.run(gh, FakeGit(), data, crew_world(data, *CREW[:3]), None, TODAY, names(*CREW[:3]))
    assert len([i for i in gh.issues if i["title"].startswith("Tanzende")]) == 1 and "0 Issues" in again[-1]


@pytest.mark.parametrize("text, name, expected", [
    ("ERIKA UND TOM LABUDE Trainer", "Erika Labude", True),
    ("ERIKA UND TOM LABUDE Trainer", "Tom Labude", True),
    ("Workshop mit Anna & Bernd Muster", "Anna Muster", True),
    ("Workshop mit Anna Beispiel & Bernd Muster", "Anna Muster", False),  # Anna hat einen eigenen Nachnamen
    ("Hanna und Bernd Muster", "Anna Muster", False),
    ("Anna tanzt. Bernd Muster auch", "Anna Muster", False),
])
def test_mentions_reads_capitals_and_couples_with_one_surname(text, name, expected):
    assert c.mentions(text, name) is expected


def test_copilot_keeps_couples_with_a_shared_surname():
    run = fake_run(json.dumps({"people": [{"name": "Erika Labude", "role": "teacher"}, {"name": "Tom Labude", "role": "teacher"}]}))
    assert Copilot(run).people(["ERIKA UND TOM LABUDE Trainer"]) == [("Erika Labude", 0, "teacher"), ("Tom Labude", 0, "teacher")]


# --- Mehrere Profile ---

FACEBOOK, CHANNEL, SITE = "https://www.facebook.com/share/1ACd/", "https://youtube.com/@annamuster", "https://annamuster.example/"


def revised(data, comment, changes, routes=(SITE, CHANNEL), **kw):
    probe = d.Probe(client({u: page() for u in routes}), data)
    return comment_event(issue_for(dancer(description="Tanzt.", **kw)), comment, FakeReviser(changes), data, probe=probe)[0]


def test_all_profiles_of_a_comment_reach_the_file(data):
    gh = revised(data, f"Profile sind\n{INSTA}\n{FACEBOOK}\n{CHANNEL}", {"more": [INSTA, FACEBOOK, CHANNEL, CHANNEL]}, url=SITE)
    body = gh.updated[0][2]
    assert f"| Weitere Adressen | {INSTA} · {FACEBOOK} · {CHANNEL} |" in body  # auch das @ in der Adresse bleibt heil
    assert "Nicht auf der Karte" not in gh.log[0][2]
    comment_event(issue_for(c.read_marker(body)), "ok", None, data)
    actor = Actors(data).get("anna-muster")
    assert [(a.key, a.url) for a in actor.addresses] == [("seite", SITE), ("instagram", INSTA), ("facebook", FACEBOOK), ("profil", CHANNEL)]
    assert actor.link == SITE and [label for label, _ in actor.more_links] == ["Instagram", "Facebook", "YouTube"]


def test_an_overlooked_address_is_named(data):
    gh = revised(data, f"Profile sind {INSTA} und {FACEBOOK}.", {"url": INSTA}, url="")
    assert f"Nicht auf der Karte steht: {FACEBOOK}." in gh.log[0][2]


@pytest.mark.parametrize("more,message", [(["http://x.example/"], "https"), (["https://www.instagram.com/"], "kein Profil"),
                                          (["https://weg.example/"], "nicht lesen"), (["https://www.instagram.com/wcs.marc"], "schon bekannt")])
def test_unusable_further_address_is_refused(data, more, message):
    gh = revised(data, "noch eins", {"more": more})
    assert gh.updated == [] and message in gh.log[0][2]


def test_model_may_only_return_a_list_of_texts():
    for answer, expected in [([FACEBOOK], {"more": [FACEBOOK]}), (FACEBOOK, {}), ([1], {}), ([], {})]:
        assert Copilot(fake_run(json.dumps({"changes": {"more": answer}}))).revise(dancer(), "x") == expected
