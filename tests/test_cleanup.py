import json
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from tests.test_candidates import TODAY
from tests.test_discover import rss
from wcsnews import cleanup as k
from wcsnews import community
from wcsnews.actors import Actors
from wcsnews.candidates import Git, GitHub

REAL_DATA = Path(__file__).parent.parent / "data"
FEED = "https://alt.example/feed"
SOURCE = {"name": "Alt", "kind": "news", "url": FEED}
LONG_AGO = TODAY - timedelta(days=500)


NEW_FEED, CALENDAR = "https://neu.example/feed", "https://kal.example/c.ics"
TYPES = {"seite": 'type = "page"', "blog": 'type = "feed"\nkind = "news"', "kalender": 'type = "calendar"\nrole = "local"\nformat = "ical"'}


def write(folder, name, listed="", **addresses):
    blocks = [f'[[address]]\nkey = "{key}"\n{TYPES[key]}\nurl = "{url}"\n' for key, url in addresses.items()]
    (folder / "akteure" / f"{name}.toml").write_text(f'name = "{name.title()}"\n{listed}\n' + "\n".join(blocks), encoding="utf-8")


@pytest.fixture
def data(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    shutil.copy(REAL_DATA / "event-types.toml", folder)
    (folder / "items.json").write_text('{"items": []}', encoding="utf-8")
    (folder / "akteure").mkdir()
    write(folder, "alt", listed='listed = true\nregion = "Köln"\nkind = "community"\ndescription = "Gruppe."', seite="https://alt.example/", blog=FEED)
    write(folder, "neu", blog=NEW_FEED)
    write(folder, "kal", listed='region = "Köln"', kalender=CALENDAR)
    return folder


def client(routes):
    return httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, content=routes[str(r.url)]) if str(r.url) in routes else httpx.Response(404)))


def ical(day):
    return (f"BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:1\nSUMMARY:Party\nDTSTART:{day.strftime('%Y%m%d')}T190000\n"
            "END:VEVENT\nEND:VCALENDAR").encode()


# --- Finden ---


@pytest.mark.parametrize("feed,last,expected", [
    (rss(), None, ""),
    (rss(last=LONG_AGO), None, "letzter Beitrag am"),
    (rss(last=LONG_AGO), TODAY - timedelta(days=20), ""),  # der Feed der Seite kennt einen neueren Beitrag
    (rss(n=0), None, "keinen Beitrag"),
    (rss(title="Kurs {i}: 20 % Rabatt"), None, "überwiegend Werbung"),
    (rss(n=3, title="Kurs {i}: 20 % Rabatt"), None, ""),  # zu wenige Beiträge für ein Urteil
])
def test_source_reason(feed, last, expected):
    reason = k.source_reason(client({FEED: feed}), SOURCE, last, TODAY)
    assert expected in reason and bool(reason) == bool(expected)


def test_unreachable_right_now_is_no_reason_but_a_month_is(data):
    assert k.source_reason(client({}), SOURCE, LONG_AGO, TODAY) == ""
    status = data / "source-status.json"
    community.record_status(status, {FEED: False}, TODAY - timedelta(days=30))
    community.record_status(status, {FEED: False, "https://neu.example/feed": False}, TODAY)
    found = k.find(client({}), data, TODAY)
    assert [(f.name, f.reason) for f in found] == [("Alt", f"antwortet seit {TODAY - timedelta(days=30)} nicht")]


def test_record_status_keeps_other_addresses(tmp_path):
    path = tmp_path / "s.json"
    community.record_status(path, {"a": False}, LONG_AGO)
    community.record_status(path, {"b": True}, TODAY)
    status = json.loads(path.read_text())
    assert status["a"]["down_since"] == LONG_AGO.isoformat() and status["b"]["down_since"] is None


def test_calendar_without_upcoming_events(data):
    url = "https://kal.example/c.ics"
    assert k.find(client({url: ical(TODAY + timedelta(days=5))}), data, TODAY) == []
    [found] = k.find(client({url: ical(LONG_AGO)}), data, TODAY)
    assert found.what == "calendar"
    assert k.find(client({url: b"<html>Wartung</html>"}), data, TODAY)  # leerer Kalender, der Inhaber entscheidet


# --- Entfernen ---


@pytest.mark.parametrize("address,effect", [("blog", "übrigen Adressen bleiben"), ("seite", "verlässt er die Sammlung")])
def test_the_pr_says_what_follows(data, address, effect):
    assert effect in k.consequence(Actors(data), k.Finding("source", "Alt", FEED, "still", "alt", address))


def test_the_last_address_deletes_the_actor(data):
    assert "ganz gelöscht" in k.consequence(Actors(data), k.Finding("source", "Neu", NEW_FEED, "still", "neu", "blog"))


# --- Der Lauf ---


class FakeGitHub:
    def __init__(self, prs=()):
        self.prs, self.created = list(prs), []

    def default_branch(self):
        return "main"

    def cleanup_prs(self, prefix):
        return self.prs

    def create_pr(self, head, base, title, body):
        self.created.append((head, title))
        return {"number": len(self.created)}


def old_pr(finding, state="closed", merged=None, closed=TODAY):
    return {"head": {"ref": f"{k.PREFIX}{finding.slug}-2026-01-01"}, "state": state, "merged_at": merged,
            "closed_at": None if state == "open" else f"{closed.isoformat()}T10:00:00Z"}


def test_closed_pr_means_keep_for_a_while():
    f = k.Finding("source", "Alt", FEED, "still")
    assert k.already_proposed([old_pr(f, state="open")], f, TODAY)
    assert k.already_proposed([old_pr(f)], f, TODAY)
    assert not k.already_proposed([old_pr(f, closed=TODAY - timedelta(days=k.KEEP_DAYS))], f, TODAY)
    assert not k.already_proposed([old_pr(f, merged="2026-12-01T00:00:00Z")], f, TODAY)
    assert not k.already_proposed([old_pr(k.Finding("source", "Alt", "https://andere.example/", ""))], f, TODAY)


def test_a_renamed_source_stays_kept():
    before, after = (k.Finding("source", name, FEED, "still", actor, "blog") for name, actor in (("Alt", ""), ("Ganz neu", "alt")))
    assert k.already_proposed([old_pr(before)], after, TODAY)


def test_one_pr_at_a_time_per_actor(data):
    f = k.Finding("source", "Alt", FEED, "still", "alt", "blog")
    page = k.Finding("site", "Alt", "https://alt.example/", "stumm", "alt", "seite")
    assert k.waits_for_other([old_pr(f, state="open")], page) and not k.waits_for_other([old_pr(f)], page)


def test_run_checks_nothing_when_enough_prs_are_open(data):
    prs = [old_pr(k.Finding("source", str(n), str(n), ""), state="open") for n in range(k.MAX_OPEN)]
    log = k.run(FakeGitHub(prs), None, data, None, TODAY)
    assert "entfällt" in log[0]


def test_each_finding_gets_its_own_branch_from_main(data, monkeypatch):
    """Mit echtem Git: Jeder Branch entfernt genau eine Quelle, main bleibt unberührt."""
    repo = data.parent
    git = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True, text=True).stdout  # noqa: E731
    git("init", "-q", "-b", "main")
    git("config", "user.name", "t")
    git("config", "user.email", "t@example.org")
    git("config", "commit.gpgsign", "false")
    git("init", "-q", "--bare", "origin.git")
    git("remote", "add", "origin", "origin.git")
    git("add", "data")
    git("commit", "-qm", "Anfang")
    monkeypatch.chdir(repo)
    old = rss(last=LONG_AGO)
    http = client({FEED: old, NEW_FEED: old, "https://kal.example/c.ics": ical(TODAY + timedelta(days=5))})
    gh = FakeGitHub()
    k.run(gh, Git(), data, http, TODAY)
    assert len(gh.created) == 2 and git("status", "--porcelain", "data") == ""
    left = [git("ls-tree", "-r", "--name-only", head, "data/akteure").split() for head, _ in gh.created]
    assert left == [[f"data/akteure/{n}.toml" for n in names] for names in (["alt", "kal", "neu"], ["alt", "kal"])]
    assert FEED not in git("show", f"{gh.created[0][0]}:data/akteure/alt.toml")
    assert git("ls-remote", "origin").count("refs/heads/aufraeumen/") == 2


def test_cleanup_prs_reads_all_pages():
    pages = {"1": [{"head": {"ref": "aufraeumen/a"}}, {"head": {"ref": "kandidat/1"}}], "2": [{"head": {"ref": "aufraeumen/b"}}]}
    http = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=pages.get(r.url.params["page"], []))))
    assert len(GitHub("o/r", "t", http).cleanup_prs("aufraeumen/")) == 2
