import json
import shutil
import subprocess
from datetime import date
from pathlib import Path

import httpx
import pytest

from wcsnews import candidates as c
from wcsnews.memory import Memory
from wcsnews.actors import Actors

REAL_DATA = Path(__file__).parent.parent / "data"
TODAY = date(2026, 12, 22)
UC = "UC" + "a" * 22


def cand(**kw):
    base = dict(kind="blog", name="Neuer Blog", url="https://neu.example.org/blog/", region="Wien")
    return c.Candidate(**{**base, **kw})


@pytest.fixture
def data(tmp_path):
    shutil.copytree(REAL_DATA / "akteure", tmp_path / "akteure")
    (tmp_path / "rejected.toml").write_text("# leer\n", encoding="utf-8")  # die echte Datei füllt der Automat
    return tmp_path


class FakeGit:
    def __init__(self):
        self.calls = []

    def start_branch(self, branch):
        self.calls.append(("branch", branch))

    def reset_to(self, branch):
        self.calls.append(("reset", branch))

    def publish_branch(self, message, branch, retry=False):
        self.calls.append(("push-branch", message, branch))

    def publish_main(self, message, main):
        self.calls.append(("push-main", message, main))


class FakeGitHub:
    def __init__(self, issues=()):
        self.issues = list(issues)
        self.log = []

    def default_branch(self):
        return "main"

    def open_candidates(self):
        return self.issues

    prs = ()

    def open_candidate_prs(self):
        return list(self.prs)

    def create_issue(self, title, body):
        issue = {"number": 40 + len(self.issues), "title": title, "body": body}
        self.issues.append(issue)
        self.log.append(("issue", title))
        return issue

    def comment(self, number, text):
        self.log.append(("comment", number, text))

    def add_label(self, number, label):
        self.log.append(("label", number, label))

    def close(self, number):
        self.log.append(("close", number))

    def create_pr(self, head, base, title, body):
        self.log.append(("pr", head, base, title, body))
        return {"number": 77}


def issue_for(cd, number=5, labels=("kandidat",), user="github-actions[bot]", state="open"):
    return {"number": number, "body": c.issue_body(cd), "state": state, "user": {"login": user},
            "labels": [{"name": name} for name in labels]}


def event(issue, text=None, sender="ZyanKLee", action="created"):
    e = {"issue": issue, "sender": {"login": sender}, "action": action}
    if text is not None:
        e["comment"] = {"body": text}
    return e


# --- Daten und Einträge ---


def test_real_data_files_load():
    c.check_data(REAL_DATA)


@pytest.mark.parametrize("candidate,needles", [
    (cand(kind="youtube", youtube=UC, url=""), [f'youtube = "{UC}"']),
    (cand(), ['kind = "news"']),
    (cand(kind="community", site_kind="dancer", description="Tanzt.", feed="https://neu.example.org/feed"),
     ['kind = "dancer"', "listed = true", 'key = "seite"', 'key = "blog"']),
    (cand(kind="calendar", url="https://neu.example.org/cal.ics"), ['format = "ical"', 'region = "Wien"']),
])
def test_entry_gets_its_own_file_as_shown_on_the_card(data, candidate, needles):
    filename, block = c.entry_block(c.validate(candidate))
    c.add_entry(data, c.validate(candidate))
    assert filename == "akteure/neuer-blog.toml" and (data / filename).read_text(encoding="utf-8") == block
    assert all(needle in block for needle in needles)
    c.check_data(data)


def test_entry_escapes_quotes_and_newlines(data):
    c.add_entry(data, c.validate(cand(name='Der "Blog"\nmit Zeilenumbruch')))
    c.check_data(data)
    assert 'Der \\"Blog\\" mit Zeilenumbruch' in next((data / "akteure").glob("der-blog*")).read_text(encoding="utf-8")


@pytest.mark.parametrize("bad", [
    cand(kind="unsinn"), cand(name=" "), cand(url="http://x.example/"), cand(url=""),
    cand(kind="youtube", youtube="UCkurz", url=""), cand(kind="community", region=""),
    cand(kind="community", site_kind="shop"),
])
def test_validate_rejects(bad):
    with pytest.raises(ValueError):
        c.validate(bad)


def test_identity_ignores_scheme_www_slash_and_case():
    assert c.normalize_url("https://WWW.Example.org/Blog/") == c.normalize_url("https://example.org/blog")
    assert c.identities(cand(kind="youtube", youtube=UC)) == {f"youtube:{UC}", "neu.example.org/blog"}


def test_known_identities_cover_sources_sites_calendars_and_rejected(data):
    c.add_rejected(data, cand(), "Werbung", TODAY)
    known = c.known_identities(data)
    assert "wcsstuttgart.dance/feed.xml" in known and "wcsstuttgart.dance/calendar.ics" in known
    assert "neu.example.org/blog" in known


# --- Karte ---


def test_card_round_trips_and_resists_markup_injection():
    evil = cand(name="X --> <script>", description="@alle |Tabelle|", titles=["@bot", "a --> b"],
                facts={"Werbeanteil": "5 %"})
    body = c.issue_body(evil)
    assert c.read_marker(body).name == "X --> <script>"
    visible = body.split("-->", 1)[1]
    assert "@alle" not in visible and "@\u200balle" in visible and "@bot" not in visible
    assert body.startswith("<!-- wcsnews-candidate ") and "-->" not in body.split("-->", 1)[0]


def test_backticks_in_name_cannot_break_out_of_code_block():
    body = c.issue_body(cand(name="Böse ```\n**fett**"))
    assert "````toml" in body and c.read_marker(body).name == "Böse ``` **fett**"


def test_card_without_marker_is_refused():
    with pytest.raises(ValueError):
        c.read_marker("Hallo")


@pytest.mark.parametrize("text,expected", [
    ("ok", ("ok", "")), ("OK 👍", ("ok", "")), ("ja.", ("ok", "")),
    ("nein", ("nein", "")), ("Nein, weil Werbung", ("nein", "Werbung")), ("nein - zu kommerziell", ("nein", "zu kommerziell")),
    ("ok, aber ändere die Stadt", ("unklar", "")), ("vielleicht", ("unklar", "")), ("", ("unklar", "")),
])
def test_parse_reply(text, expected):
    assert c.parse_reply(text) == expected


# --- Vorschlag ---


def test_propose_creates_issue(data):
    gh = FakeGitHub()
    assert c.propose(gh, data, cand()).status == "issue"
    assert gh.log == [("issue", "Blog oder Microblog: Neuer Blog")]


def test_propose_skips_known_rejected_open_and_over_limit(data):
    gh = FakeGitHub()
    assert "schon bekannt" in c.propose(gh, data, cand(url="https://wcsstuttgart.dance/feed.xml")).message
    c.add_rejected(data, cand(), "Werbung", TODAY)
    assert "schon bekannt" in c.propose(gh, data, cand()).message
    other = cand(name="Anderer", url="https://anders.example.org/")
    assert c.propose(gh, data, other).status == "issue"
    assert "schon als Issue" in c.propose(gh, data, other).message
    third = c.propose(gh, data, cand(name="Dritter", url="https://dritter.example.org/"), limit=1)
    assert third.status == "skipped" and "warten schon" in third.message
    assert len(gh.issues) == 1


def pr(number):
    return {"head": {"ref": f"kandidat/{number}"}}


def test_free_slots_counts_issues_then_prs_without_double_counting():
    gh = FakeGitHub([issue_for(cand(), number=1), issue_for(cand(url="https://b.example.org/"), number=2)])
    assert c.free_slots(gh) == 3
    gh.prs = [pr(1), pr(9)]  # PR zu Issue 1 zählt nicht doppelt, PR 9 hat kein offenes Issue
    assert c.free_slots(gh) == 2
    gh.prs = [pr(n) for n in range(10, 20)]
    assert c.free_slots(gh) == 0  # nie negativ


def test_check_budget_scales_with_slots_and_is_capped():
    assert [c.check_budget(n) for n in (0, 1, 3, 5)] == [0, 5, 15, 25]
    assert c.check_budget(10) == c.MAX_CHECKS


def test_propose_stops_when_prs_fill_the_slots(data):
    gh = FakeGitHub()
    gh.prs = [pr(n) for n in range(10, 15)]
    assert "warten schon" in c.propose(gh, data, cand()).message


# --- Antwort ---


def test_ok_opens_pr_with_closes_and_labels_issue(data):
    gh, git, issue = FakeGitHub(), FakeGit(), issue_for(cand())
    c.handle_event(gh, git, data, "ZyanKLee", "issue_comment", event(issue, "ok"), TODAY)
    assert git.calls == [("branch", "kandidat/5"), ("push-branch", "Quelle aufnehmen: Neuer Blog", "kandidat/5")]
    kind, head, base, title, body = gh.log[0]
    assert (kind, head, base) == ("pr", "kandidat/5", "main") and "Closes #5" in body
    assert ("label", 5, "angenommen") in gh.log
    assert "neu.example.org/blog" in c.known_identities(data) and Actors(data).get("neuer-blog")


def test_nein_records_reason_pushes_main_and_closes(data):
    gh, git, issue = FakeGitHub(), FakeGit(), issue_for(cand())
    c.handle_event(gh, git, data, "ZyanKLee", "issue_comment", event(issue, "nein, weil Werbung"), TODAY)
    assert git.calls == [("push-main", "Abgelehnt: Neuer Blog", "main")]
    assert [e[0] for e in gh.log] == ["label", "comment", "close"] and ("label", 5, "abgelehnt") in gh.log
    [entry] = Memory(data).rejections()
    assert entry["reason"] == "Werbung" and entry["id"] == "neu.example.org/blog"


def test_closing_without_comment_rejects_without_reason(data):
    gh, git, issue = FakeGitHub(), FakeGit(), issue_for(cand(), state="closed")
    c.handle_event(gh, git, data, "ZyanKLee", "issues", event(issue, action="closed"), TODAY)
    assert Memory(data).rejections()[0].get("reason") is None and ("close", 5) in gh.log


def test_unclear_reply_gets_hint_and_changes_nothing(data):
    gh, git, issue = FakeGitHub(), FakeGit(), issue_for(cand())
    c.handle_event(gh, git, data, "ZyanKLee", "issue_comment", event(issue, "ok, aber Stadt Linz"), TODAY)
    assert git.calls == [] and gh.log == [("comment", 5, c.HINT)]


@pytest.mark.parametrize("kw", [
    dict(sender="fremder"),                      # nicht der Inhaber
])
def test_stranger_is_ignored(data, kw):
    gh, git = FakeGitHub(), FakeGit()
    result = c.handle_event(gh, git, data, "ZyanKLee", "issue_comment", event(issue_for(cand()), "ok", **kw), TODAY)
    assert "Ignoriert" in result and git.calls == [] and gh.log == []


@pytest.mark.parametrize("issue", [
    issue_for(cand(), labels=("kandidat", "angenommen")),   # PR läuft schon, Merge schließt das Issue
    issue_for(cand(), labels=("kandidat", "abgelehnt")),
    issue_for(cand(), labels=()),                            # kein Fund
    issue_for(cand(), user="ZyanKLee"),                     # nicht vom Automaten angelegt
    {**issue_for(cand()), "pull_request": {}},               # PR statt Issue
])
def test_other_issues_are_ignored(data, issue):
    gh, git = FakeGitHub(), FakeGit()
    for name, e in [("issue_comment", event(issue, "ok")), ("issues", event(issue, action="closed"))]:
        assert "Ignoriert" in c.handle_event(gh, git, data, "ZyanKLee", name, e, TODAY)
    assert git.calls == [] and gh.log == []


def test_broken_data_after_edit_stops_before_any_push(data, monkeypatch):
    monkeypatch.setattr(c, "check_data", lambda d: (_ for _ in ()).throw(ValueError("kaputt")))
    gh, git = FakeGitHub(), FakeGit()
    with pytest.raises(ValueError):
        c.handle_event(gh, git, data, "ZyanKLee", "issue_comment", event(issue_for(cand()), "ok"), TODAY)
    assert git.calls == [("branch", "kandidat/5")] and gh.log == []


# --- GitHub-Schnittstelle ---


def test_github_client_sends_expected_requests():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, json.loads(request.content or b"null")))
        return httpx.Response(200, json=[{"number": 1}, {"number": 2, "pull_request": {}}])

    client = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    gh = c.GitHub("o/r", "token", client)
    assert gh.open_candidates() == [{"number": 1}]
    gh.close(1)
    assert seen[1] == ("PATCH", "/repos/o/r/issues/1", {"state": "closed", "state_reason": "not_planned"})


# --- Liegengebliebenes nachholen, mehrere Funde zugleich ---


def by(login, text):
    return {"user": {"login": login}, "body": text}


def test_answer_all_picks_up_only_unanswered_comments_of_the_owner(data):
    class Threads(FakeGitHub):
        def comments(self, number):
            return threads[number]

    sites = [cand(name=f"S{n}", url=f"https://s{n}.example.org/") for n in range(5)]
    issues = [issue_for(cd, number=n) for n, cd in enumerate(sites)]
    threads = {0: [by("ZyanKLee", "ok")], 1: [by("ZyanKLee", "nein, weil Tanzschule")], 2: [],
               3: [by("ZyanKLee", "Ort ist Linz"), by("github-actions[bot]", "Geändert")], 4: [by("fremd", "ok")]}
    gh, git = Threads(issues), FakeGit()
    log, ok = c.answer_all(gh, git, data, "ZyanKLee", TODAY)
    assert ok and [line[:2] for line in log] == ["#0", "#1"]
    assert [x[0] for x in git.calls] == ["reset", "branch", "push-branch", "reset", "reset", "push-main", "reset"]
    assert Memory(data).rejections()[0]["reason"] == "Tanzschule"


def test_answer_all_goes_on_after_a_failure(data):
    class Broken(FakeGitHub):
        def comments(self, number):
            return [by("ZyanKLee", "ok")]

        def create_pr(self, head, *rest):
            if head == "kandidat/1":
                raise httpx.HTTPError("not permitted")
            return super().create_pr(head, *rest)

    gh = Broken([issue_for(cand(name=f"S{n}", url=f"https://s{n}.example.org/"), number=n) for n in (1, 2)])
    log, ok = c.answer_all(gh, FakeGit(), data, "ZyanKLee", TODAY)
    assert not ok and log[0].startswith("::error::#1") and log[1].startswith("#2: PR #77")


@pytest.fixture
def checkout(data, tmp_path_factory, monkeypatch):
    """Ein echtes Repository mit unseren Daten als Arbeitsverzeichnis: (Pfad, git-Befehl)."""
    root = tmp_path_factory.mktemp("git")

    def git(*args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout

    git("init", "-q", "--bare", "-b", "main", str(root / "origin.git"))
    git("clone", "-q", str(root / "origin.git"), str(root / "work"))
    work = root / "work"
    git("config", "user.name", "t", cwd=work)
    git("config", "user.email", "t@example.org", cwd=work)
    git("checkout", "-q", "-b", "main", cwd=work)
    shutil.copytree(data, work / "data")
    git("add", ".", cwd=work)
    git("commit", "-qm", "start", cwd=work)
    git("push", "-q", "-u", "origin", "main", cwd=work)
    monkeypatch.chdir(work)
    return work, git


def test_simultaneous_finds_merge_without_conflict_and_a_retry_may_push_again(checkout):
    work, git = checkout
    repo = c.Git()
    for number in (24, 25, 26, 25):  # die zweite 25 ist der neue Versuch nach einem Fehler
        repo.reset_to("main")
        c.accept(FakeGitHub(), repo, work / "data",
                 issue_for(cand(kind="community", name=f"S{number}", url=f"https://s{number}.example.org/", description="Gruppe."), number=number))
    repo.reset_to("main")
    for number in (24, 25, 26):
        git("merge", "-q", "--no-edit", f"origin/kandidat/{number}", cwd=work)
    c.check_data(work / "data")
    assert {"S24", "S25", "S26"} <= {s["name"] for s in Actors(work / "data").collection()}


def test_a_rejection_that_collides_is_made_up_for_in_the_same_run(checkout):
    work, git = checkout
    repo, gh = c.Git(), FakeGitHub()
    c.reject(gh, repo, work / "data", issue_for(cand(name="Entdecker", url="https://a.example.org/")), "Werbung", TODAY)
    git("reset", "-q", "--hard", "HEAD~1", cwd=work)  # der andere Lauf kennt diese Ablehnung noch nicht
    waiting = issue_for(cand(name="Wartend", url="https://b.example.org/"), number=6)
    with pytest.raises(subprocess.CalledProcessError):
        c.reject(gh, repo, work / "data", waiting, "aus Lille", TODAY)
    repo.reset_to("main")  # so beginnt answer_all
    c.reject(gh, repo, work / "data", waiting, "aus Lille", TODAY)
    c.check_data(work / "data")
    assert [r["name"] for r in Memory(work / "data").rejections()][-2:] == ["Entdecker", "Wartend"]
    assert git("rev-parse", "HEAD", "origin/main", cwd=work).split()[0] == git("ls-remote", "origin", "main", cwd=work).split()[0]


@pytest.mark.parametrize("status", [204, 403])
def test_own_pull_request_starts_its_tests(status, capsys):
    seen = []

    def handler(request):
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(201, json={"number": 9}) if request.url.path.endswith("/pulls") else httpx.Response(status)

    gh = c.GitHub("o/r", "t", httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler)))
    assert gh.create_pr("kandidat/9", "main", "T", "B") == {"number": 9}
    assert seen[1] == ("/repos/o/r/actions/workflows/tests.yml/dispatches", {"ref": "kandidat/9"})
    assert ("::warning::" in capsys.readouterr().out) == (status == 403)  # der Pull Request steht trotzdem


# --- Funde zu bekannten Akteuren ---


def lea(**kw):
    return cand(**{"kind": "youtube", "name": "Lea Hörner", "url": "", "youtube": UC, "region": "", **kw})


def ok(data, cd):
    gh, git = FakeGitHub(), FakeGit()
    c.handle_event(gh, git, data, "ZyanKLee", "issue_comment", event(issue_for(cd), "ok"), TODAY)
    return gh, git


def test_card_names_the_known_actor_and_ok_adds_only_the_address(data):
    gh = FakeGitHub()
    c.propose(gh, data, lea())
    body = gh.issues[0]["body"]
    assert "gehört zu | lea hörner (`lea-hoerner`)" in body.lower() and "Ergänzung in `data/akteure/lea-hoerner.toml`" in body
    assert "listed" not in body and c.read_marker(body).actor == "lea-hoerner"
    before = Actors(data).get("lea-hoerner")
    gh, git = ok(data, c.read_marker(body))
    after = Actors(data).get("lea-hoerner")
    assert after.addresses[:1] == before.addresses and after.addresses[1].fields["youtube"] == UC
    assert (after.name, after.listed, after.description) == (before.name, True, before.description)
    assert git.calls[1][1] == "Adresse ergänzen: Lea Hörner"


def test_no_rejects_the_address_and_keeps_the_actor(data):
    c.handle_event(FakeGitHub(), FakeGit(), data, "ZyanKLee", "issue_comment",
                   event(issue_for(cand(kind="community", site_kind="dancer", name="Vanessa Bachmann", actor="vanessa-bachmann")), "nein"), TODAY)
    assert Memory(data).rejections()[0]["id"] == "neu.example.org/blog" and Actors(data).get("vanessa-bachmann")


def test_an_actor_without_entry_joins_the_collection_but_keeps_its_region(data):
    ok(data, cand(kind="community", name="Hep Cat Club", region="Überregional", description="Verein.", site_kind="club"))
    actor = Actors(data).get("hep-cat-club")
    assert (actor.listed, actor.kind, actor.region, actor.link) == (True, "club", "Augsburg", "https://neu.example.org/blog/")


def test_old_cards_without_actor_are_matched_when_accepted(data):
    ok(data, lea())
    assert len(Actors(data).get("lea-hoerner").addresses) == 2


def test_owner_can_correct_the_actor(data):
    from tests.test_review import FakeReviser, comment_event

    issue = issue_for(lea(actor="lea-hoerner"))
    for wanted, expected in [("Marc Heldt", "marc-heldt"), ("", "")]:
        gh, _ = comment_event(issue, "falsch", FakeReviser({"actor": wanted}), data)
        assert c.read_marker(gh.updated[0][2]).actor == expected
    gh, _ = comment_event(issue, "gehört zu Niemand", FakeReviser({"actor": "Niemand"}), data)
    assert gh.updated == [] and "kenne ich nicht" in gh.log[0][2]


@pytest.mark.parametrize("candidate,message", [
    (cand(kind="community", description=""), "Beschreibung"), (lea(actor=""), "heißen beide"), (lea(actor="weg"), "gibt es nicht")])
def test_ok_without_all_facts_says_what_is_missing(data, candidate, message):
    gh, git = ok(data, candidate)
    assert git.calls == [] and [x[0] for x in gh.log] == ["comment"] and message in gh.log[0][2]
