import json
from functools import partial

import pytest

from tests.test_candidates import FakeGit, FakeGitHub, TODAY, cand, issue_for
from tests.test_discover import client, data, page, write_events  # noqa: F401
from tests.test_people import dancer, names
from tests.test_review import FakeReviser, comment_event, fake_run
from wcsnews import candidates as c
from wcsnews import discover as d
from wcsnews.copilot import Copilot
from wcsnews.describing import describe, material, usable

GOOD = "Verein mit Social an jedem Mittwoch und Kursen für mehrere Level."
HOME = "Wir laden jeden Mittwoch zum Social. Kurse in drei Leveln."


def site(**kw):
    return cand(**{"kind": "community", "name": "WCS Linz", "url": "https://wcs.example/", "region": "Linz", "description": "Entdecke uns!", **kw})


def world():
    return client({"https://wcs.example/verein": page(body="Gegründet von Tanzenden aus Linz."),
                   "https://wcs.example/": page(body=HOME + "<script>var geheim</script>", links='<a href="/verein">Der Verein</a>')})


def test_material_reads_home_and_about_page_without_scripts():
    home, about = material(world(), site())
    assert "jeden Mittwoch" in home and "geheim" not in home and "Gegründet" in about


def test_material_for_people_is_the_text_around_the_name_not_instagram():
    text = "Anfang " + "x " * 800 + "Tanzlehrerin Anna Muster aus Linz lehrt Technik. Anna Muster tritt auf. " + "y " * 800 + "Ende"
    http = client({"https://fest.example/": page(body=text)})
    [spot] = material(http, dancer(sources=["https://fest.example/x"]))
    assert "Tanzlehrerin Anna Muster aus Linz" in spot and "Anfang" not in spot and "Ende" not in spot
    assert not any("instagram" in u for u in http.calls)


@pytest.mark.parametrize("text,quotes,ok", [
    (GOOD, ["jeden Mittwoch zum Social", "Kurse in drei  LEVELN"], True),  # Leerraum und Großschreibung zählen nicht
    (GOOD, ["jeden Mittwoch zum Social", "seit 1995 aktiv"], False), (GOOD, [], False), (GOOD, ["…"], False),
    ("Entdecke jeden Mittwoch den Social in Linz und Umgebung.", ["jeden Mittwoch"], False),
    (GOOD.replace(".", "!"), ["jeden Mittwoch"], False), ("Verein in Linz.", ["jeden Mittwoch"], False), (GOOD * 5, ["jeden Mittwoch"], False)])
def test_usable_needs_proof_length_and_tone(text, quotes, ok):
    assert usable(text, quotes, [HOME]) is ok


def down(found, texts):
    raise c.ReviewerUnavailable("weg")


@pytest.mark.parametrize("writer,note", [(down, "antwortete nicht"), (lambda f, t: (GOOD, ["erfunden"]), "nicht belegt")])
def test_failure_keeps_the_old_text_and_says_so(writer, note):
    found = describe(world(), writer, site())
    assert found.description == "Entdecke uns!" and note in found.facts["Beschreibung"]


def test_only_accepted_community_finds_are_described(data):
    asked = []

    def writer(found, texts):
        asked.append(found.name)
        return GOOD, ["jeden Mittwoch zum Social"]

    gh, step = FakeGitHub(), partial(describe, world(), writer)
    from wcsnews.review import Review
    c.propose(gh, data, site(name="Weg", url="https://weg.example/"), review=lambda x: Review("reject", "x"), today=TODAY, describe=step)
    assert asked == [] and describe(world(), writer, cand(kind="blog")).description == cand(kind="blog").description
    c.propose(gh, data, site(), today=TODAY, describe=step)
    new = c.read_marker(gh.issues[-1]["body"])
    assert asked == ["WCS Linz"] and new.description == GOOD and GOOD in c.entry_block(new)[1]


def test_run_describes_people_from_their_announcements(data):
    write_events(data, [("Workshop mit Anna Muster", "https://fest.example/x", "Linz", "workshop")])
    http = client({"https://fest.example/x": page(body="ADTV-Tanzlehrerin Anna Muster aus Linz lehrt Technik.")})
    text = "ADTV-Tanzlehrerin aus Linz, Workshops zu Technik."
    gh = FakeGitHub()
    d.run(gh, FakeGit(), data, http, None, TODAY, names("Anna Muster"), partial(describe, http, lambda f, t: (text, ["Tanzlehrerin Anna Muster aus Linz"])))
    assert c.read_marker(gh.issues[0]["body"]).description == text


def test_copilot_returns_text_and_quotes_or_is_unavailable():
    run = fake_run(json.dumps({"description": GOOD, "quotes": ["jeden Mittwoch", 3]}))
    assert Copilot(run).describe(site(), [HOME]) == (GOOD, ["jeden Mittwoch"])
    asked = run.calls[0][0][2]
    assert HOME in asked and '{"description": "die Beschreibung"' in asked and "Entdecke uns!" not in asked  # der Werbetext färbt sonst ab
    with pytest.raises(c.ReviewerUnavailable):
        Copilot(fake_run("{}")).describe(site(), [HOME])


def test_revise_prompt_carries_the_style():
    run = fake_run('{"changes": {}}')
    Copilot(run).revise(site(), "Beschreibung ist dürftig")
    assert '{"changes": {"feldname": "neuer Wert", "more": ["https://…"]}}' in run.calls[0][0][2] and "So klingt eine gute Beschreibung" in run.calls[0][0][2]


def test_new_description_by_comment_clears_the_hint(data):
    found = site(facts={"Beschreibung": "bitte prüfen", "Fundort": "x"})
    gh, _ = comment_event(issue_for(found), "schreib es neu", FakeReviser({"description": GOOD}), data)
    new = c.read_marker(gh.updated[0][2])
    assert new.description == GOOD and new.facts == {"Fundort": "x"}


def test_long_name_asks_for_a_check_until_it_is_changed(data):
    gh = FakeGitHub()
    c.propose(gh, data, site(name="Tanzen am Fluss, komm vorbei und finde deine Leute"))
    c.propose(gh, data, site(name="Kurzer Name", url="https://kurz.example/"))
    long, short = (i["body"] for i in gh.issues)
    assert "| Name | bitte prüfen" in long and "| Name |" not in short
    after = comment_event(issue_for(c.read_marker(long)), "Name ist Tanzen am Fluss", FakeReviser({"name": "Tanzen am Fluss"}), data)[0]
    assert "| Name |" not in after.updated[0][2]


@pytest.mark.parametrize("change", [{"region": "Oberösterreich"}, {"site_kind": "info"}])
def test_question_about_kind_and_place_ends_with_the_answer(data, change):
    issue = issue_for(site(url="https://kalender.example/", facts={"Art und Ort": "bitte prüfen"}))
    after = comment_event(issue, "ist ein Kalender", FakeReviser(change), data)[0]
    assert "| Art und Ort |" in issue["body"] and "| Art und Ort |" not in after.updated[0][2]
