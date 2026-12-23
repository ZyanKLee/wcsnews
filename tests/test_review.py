import json
import subprocess
from datetime import date, timedelta

import httpx
import pytest

from tests.test_candidates import FakeGit, FakeGitHub, TODAY, cand, data, event, issue_for  # noqa: F401
from wcsnews import candidates as c
from wcsnews.memory import Memory
from wcsnews import review as r
from wcsnews.copilot import Copilot

PLACES = {"Stuttgart", "Wien"}
UC = "UC" + "b" * 22


def rss(titles, last=TODAY - timedelta(days=3), step=7, summaries=None):
    items = ""
    for n, title in enumerate(titles):
        day = last - timedelta(days=n * step)
        body = (summaries or {}).get(title, "")
        items += (f"<item><title>{title}</title><link>https://neu.example.org/{n}</link>"
                  f"<pubDate>{day.strftime('%a, %d %b %Y')} 10:00:00 +0000</pubDate>"
                  f"<description>{body}</description></item>")
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{items}</channel></rss>'.encode()


def client(routes):
    def handler(request):
        body = routes.get(str(request.url))
        return httpx.Response(200, content=body) if body is not None else httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


GERMAN = ["Der Swing Tanz am Freitag in Stuttgart", "Neues für die Tanzenden im West Coast Swing", "Das ist ein WCS Workshop mit Musik"] * 3
ADS = ["20 % Rabatt auf unseren Online-Kurs", "Use code SWING25 jetzt"]


def assess(titles, cd=None, **kw):
    cd = cd or cand()
    return r.assess(client({"https://neu.example.org/blog/": rss(titles, **kw)}), cd, TODAY, PLACES, [])


def test_clean_german_blog_is_ok_with_card_facts():
    result = assess(GERMAN)
    assert result.verdict == "ok" and result.facts["Werbeanteil"].startswith("0 von 9")
    assert result.facts["DACH-Beleg"] == "Ort Wien"
    assert result.titles == GERMAN[:3]


def test_mostly_ads_is_rejected_with_reason():
    result = assess(ADS * 4 + GERMAN[:2])
    assert result.verdict == "reject" and "überwiegend Werbung" in result.reason


def test_some_ads_is_borderline_and_lists_flagged_titles():
    result = assess(GERMAN[:6] + ADS[:1])
    assert result.verdict == "borderline" and "Rabatt" in result.facts["Auffällige Titel"]


def test_old_blog_is_rejected_as_inactive():
    assert assess(GERMAN, last=TODAY - timedelta(days=400)).verdict == "reject"


def test_few_posts_or_no_evidence_is_borderline():
    assert assess(GERMAN[:3]).verdict == "borderline"  # zu wenige Beiträge für ein klares Urteil
    english = ["Basic swing footwork", "Great lesson", "More ideas", "Another clip", "Last one"] * 2
    assert assess(english, cd=cand(region="")).verdict == "borderline"  # kein Beleg für den DACH-Raum


def test_english_blog_with_dach_region_is_ok():
    english = ["Basic swing footwork", "Great lesson", "More ideas", "Another clip", "Last one"] * 2
    assert assess(english, cd=cand(region="Wien")).verdict == "ok"


def test_blocked_host_is_rejected_without_fetching():
    assert r.assess(client({}), cand(url="https://sub.skool.com/x"), TODAY, PLACES, ["skool.com"]).verdict == "reject"


def test_unreachable_source_waits():
    assert r.assess(client({}), cand(), TODAY, PLACES, []).verdict == "wait"


def test_youtube_description_ads_count():
    atom = ('<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">'
            + "".join(f'<entry><title>Lektion {n}</title><link rel="alternate" href="https://www.youtube.com/watch?v=abcdefghi{n:02d}"/>'
                      f'<published>{(TODAY - timedelta(days=n)).isoformat()}T09:00:00+00:00</published>'
                      f'<media:group><media:description>Kurse: skool.com/x use code ABCDE1</media:description></media:group></entry>'
                      for n in range(6)) + "</feed>").encode()
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={UC}"
    result = r.assess(client({url: atom}), cand(kind="youtube", youtube=UC, url="", lang="de"), TODAY, PLACES, [])
    assert result.verdict == "reject"


def test_calendar_needs_events():
    ical = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Party\nEND:VEVENT\nEND:VCALENDAR"
    good = cand(kind="calendar", url="https://neu.example.org/c.ics", region="Wien")
    assert r.assess(client({good.url: ical.encode()}), good, TODAY, PLACES, []).verdict == "ok"
    assert r.assess(client({good.url: b"<html>"}), good, TODAY, PLACES, []).verdict == "reject"


def test_german_share_and_evidence():
    assert r.german_share("Der Tanz ist nicht für die Katz") > r.GERMAN_SHARE
    assert r.german_share("Great dance lesson tonight") == 0
    assert r.dach_evidence(cand(region=""), "Workshop in Österreich", set()).startswith("Erwähnung")
    assert r.dach_evidence(cand(region=""), "Great lesson", set()) == ""


# --- Stufe 2 und Zusammenspiel ---

BORDER = GERMAN[:6] + ADS[:1]


def check(judge, titles=BORDER):
    return r.check(cand(), client({"https://neu.example.org/blog/": rss(titles)}), judge, PLACES, [], TODAY)


def test_check_borderline_goes_to_judge():
    ok = check(lambda cd, rev: ("ok", "Rabatt nur am Rand"))
    assert ok.verdict == "ok" and ok.note == "Grenzfall: Rabatt nur am Rand" and ok.facts["Prüfung"] == "Regeln und Copilot"
    assert check(lambda cd, rev: ("reject", "Werbung")).verdict == "reject"


def test_check_waits_without_judge_or_when_it_fails():
    def broken(cd, rev):
        raise c.ReviewerUnavailable("down")
    assert check(None).verdict == "wait" and check(broken).verdict == "wait"


def test_check_clear_cases_never_call_the_judge():
    def boom(cd, rev):
        raise AssertionError("Modell darf nicht gefragt werden")
    assert check(boom, titles=GERMAN).verdict == "ok"


def test_propose_with_review_variants(data):
    gh = FakeGitHub()
    ok = c.propose(gh, data, cand(), review=lambda cd: r.Review("ok", facts={"Werbeanteil": "0 %"}, titles=["T1"], note="Grenzfall: x"))
    assert ok.status == "issue" and "Werbeanteil" in gh.issues[0]["body"] and "Grenzfall: x" in gh.issues[0]["body"]
    wait = c.propose(gh, data, cand(url="https://zwei.example.org/"), review=lambda cd: r.Review("wait", "down"))
    assert wait.status == "waiting" and len(gh.issues) == 1
    rej = c.propose(gh, data, cand(url="https://drei.example.org/"), review=lambda cd: r.Review("reject", "Werbung"), today=TODAY)
    assert rej.status == "rejected" and Memory(data).rejections()[0]["reason"] == "Werbung"


def test_propose_does_not_review_when_no_slot_free(data):
    gh = FakeGitHub()
    gh.prs = [{"head": {"ref": f"kandidat/{n}"}} for n in range(10, 15)]
    out = c.propose(gh, data, cand(), review=lambda cd: (_ for _ in ()).throw(AssertionError("geprüft")))
    assert out.status == "skipped"


# --- Copilot ---


def fake_run(answer, code=0):
    calls = []

    def run(command, **kw):
        calls.append((command, kw))
        return subprocess.CompletedProcess(command, code, stdout=answer, stderr="boom")
    run.calls = calls
    return run


def test_copilot_judge_parses_object_inside_text_and_runs_without_tools():
    run = fake_run('Hier: {"verdict": "reject", "reason": "Nur   Kurse\\nverkauf"} Ende')
    verdict = Copilot(run).judge(cand(), r.Review("borderline"))
    assert verdict == ("reject", "Nur Kurse verkauf")
    command, kw = run.calls[0]
    assert "--no-ask-user" in command and "-s" in command and kw["capture_output"] and kw["cwd"]


@pytest.mark.parametrize("answer,code", [("kein json", 0), ('{"verdict": "vielleicht", "reason": "x"}', 0),
                                         ('{"verdict": "ok", "reason": ""}', 0), ("{}", 1)])
def test_copilot_bad_answers_mean_unavailable(answer, code):
    with pytest.raises(c.ReviewerUnavailable):
        Copilot(fake_run(answer, code)).judge(cand(), r.Review("borderline"))


def test_copilot_missing_cli_is_unavailable():
    def missing(*a, **k):
        raise FileNotFoundError

    with pytest.raises(c.ReviewerUnavailable):
        Copilot(missing).ask("x")


def test_revise_keeps_only_editable_changed_string_fields():
    run = fake_run('{"changes": {"region": "Linz", "name": "Neuer Blog", "id": "x", "lang": 5, "evil": "y"}}')
    assert Copilot(run).revise(cand(), "Ort ist Linz") == {"region": "Linz"}


# --- Änderungswunsch per Kommentar ---


class FakeReviser:
    def __init__(self, changes=None, error=None):
        self.changes, self.error = changes or {}, error

    def revise(self, cd, comment):
        if self.error:
            raise self.error
        return self.changes


def comment_event(gh_issue, text, reviser, data, gh=None, probe=None):
    gh = gh or FakeGitHub()
    gh.updated = []
    gh.update_issue = lambda n, title, body: gh.updated.append((n, title, body))
    out = c.handle_event(gh, FakeGit(), data, "ZyanKLee", "issue_comment", event(gh_issue, text), TODAY, reviser=reviser, probe=probe)
    return gh, out


def test_free_text_changes_the_card_and_says_what_changed(data):
    gh, _ = comment_event(issue_for(cand(kind="community", region="Wien")), "Die Stadt ist Linz", FakeReviser({"region": "Linz"}), data)
    [(number, title, body)] = gh.updated
    assert number == 5 and c.read_marker(body).region == "Linz"
    assert gh.log == [("comment", 5, "Geändert: Ort: Wien → Linz. Passt es so, antworten Sie mit `ok`.")]


def test_invalid_or_duplicate_change_is_refused_and_card_stays(data):
    gh, _ = comment_event(issue_for(cand()), "mach http", FakeReviser({"url": "http://unsicher.example.org"}), data)
    assert gh.updated == [] and gh.log[0][2].startswith("Das geht so nicht")
    gh, _ = comment_event(issue_for(cand()), "nimm den Feed", FakeReviser({"url": "https://wcsstuttgart.dance/feed.xml"}), data)
    assert gh.updated == [] and "schon bekannt" in gh.log[0][2]


def test_no_change_or_no_model_gives_hint_and_unavailable_model_says_so(data):
    gh, _ = comment_event(issue_for(cand()), "hm", FakeReviser({}), data)
    assert gh.log == [("comment", 5, c.HINT)]
    gh, _ = comment_event(issue_for(cand()), "hm", None, data)
    assert gh.log == [("comment", 5, c.HINT)]
    gh, out = comment_event(issue_for(cand()), "Ort Linz", FakeReviser(error=c.ReviewerUnavailable("down")), data)
    assert "später" in gh.log[0][2] and gh.updated == []


def test_copilot_judge_sees_facts_of_the_find_too():
    run = fake_run('{"verdict": "ok", "reason": "hat Partys"}')
    Copilot(run).judge(cand(facts={"Termine, etwa": "WCS Party"}), r.Review("borderline", facts={"Feed": "still"}))
    prompt = run.calls[0][0][2]
    assert "WCS Party" in prompt and "still" in prompt
