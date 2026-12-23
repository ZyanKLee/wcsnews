import json
from dataclasses import replace

import httpx
import pytest

from tests.test_candidates import TODAY, cand
from tests.test_discover import client, data, page, rss  # noqa: F401
from wcsnews import candidates as c
from wcsnews import discover as d
from wcsnews import review as r
from wcsnews.copilot import JUDGE_TASK, Copilot
from wcsnews.feeds import parse_feed

ITUNES = "https://itunes.apple.com/search"
TAG = "https://mastodon.social/api/v1/timelines/tag/westcoastswing"
BSKY = "https://api.bsky.app/xrpc/app.bsky.actor.searchActors"
WP = "https://public-api.wordpress.com/rest/v1.1/read/tags/west-coast-swing/posts"


def j(value):
    return json.dumps(value).encode()


def toots(*texts):
    items = "".join(f"<item><link>https://m.example/@x/{n}</link><pubDate>Sun, 20 Dec 2026 10:00:00 +0000</pubDate>"
                    f"<description>{t}</description></item>" for n, t in enumerate(texts))
    return f'<rss version="2.0"><channel>{items}</channel></rss>'.encode()


def test_posts_without_title_use_their_beginning():
    long = "Heute Abend tanzen wir &lt;a&gt;#&lt;span&gt;westcoastswing&lt;/span&gt;&lt;/a&gt; in Dresden, " + "und danach " * 12
    short, rest = parse_feed(toots("Kurz und gut", long), {"name": "M", "url": "x"})
    assert (short.title, short.summary) == ("Kurz und gut", "")
    assert rest.title.startswith("Heute Abend tanzen wir #westcoastswing in Dresden") and rest.title.endswith(" …") and len(rest.title) <= 92
    assert rest.summary.startswith("… ")
    assert parse_feed(toots(""), {"name": "M", "url": "x"}) == []


def test_podcasts_need_the_dance_in_the_name_and_linked_episodes(data, capsys):
    shows = [{"collectionName": "WCS Talk", "feedUrl": "https://pod.example/a"}, {"collectionName": "Swing State News", "feedUrl": "https://pod.example/b"},
             {"collectionName": "Westie ohne Links", "feedUrl": "https://pod.example/c"},
             {"collectionName": "Broam WCS", "feedUrl": "https://api.riverside.com/hosting/DTwE7KVy.rss"}]
    nolink = b'<rss version="2.0"><channel><item><title>Folge</title><pubDate>Sun, 20 Dec 2026 10:00:00 +0000</pubDate></item></channel></rss>'
    http = client({ITUNES: j({"results": shows}), "https://pod.example/a": rss(), "https://pod.example/b": rss(), "https://pod.example/c": nolink,
                   "https://api.riverside.com": rss()})
    [found] = d.media(http, data)
    assert (found.kind, found.name) == ("podcast", "WCS Talk") and "Westie ohne Links" in capsys.readouterr().out
    file, block = c.entry_block(c.validate(found))
    assert file.startswith("akteure/") and 'kind = "podcast"' in block
    assert r.assess(http, found, TODAY, set(), []).facts["Beiträge geprüft"] == "8"


def toot(acct, name, text="Wir tanzen heute in Leipzig und ihr seid dabei", **account):
    url = f"https://m.example/@{acct}"
    return {"account": {"acct": acct, "url": url, "display_name": name, "note": "", **account}, "content": f"<p>{text}</p>"}


def test_microblogs_take_groups_from_dach_but_no_private_people_or_opt_outs(data):
    posts = [toot("wcs_leipzig", "WCS Leipzig", discoverable=False), toot("anna", "Anna"), toot("wcs_dc", "WCS DC", "Dance with us tonight"),
             toot("wcs_still", "WCS Still", noindex=True)]
    actors = [{"handle": "westiefeld.bsky.social", "displayName": "Westiefeld", "description": "West Coast Swing tanzen in Leipzig."},
              {"handle": "nadine.bsky.social", "displayName": "Nadine", "description": "Love West Coast Swing und Leipzig"},
              {"handle": "wcs-zu.bsky.social", "displayName": "WCS Leipzig zu", "description": "Leipzig", "labels": [{"val": "!no-unauthenticated"}]}]
    http = client({TAG: j(posts), BSKY: j({"actors": actors}), "https://m.example/": toots("Heute tanzen"), "https://bsky.app/": toots("Heute tanzen")})
    masto, blue = d.media(http, data)
    assert masto.url == "https://m.example/@wcs_leipzig.rss" and "nicht freigegeben" in masto.facts["Bitte beachten"]
    assert blue.url == "https://bsky.app/profile/westiefeld.bsky.social/rss" and "Bitte beachten" not in blue.facts
    assert not any("anna" in u or "nadine" in u for u in http.calls)


def test_blogs_must_mostly_be_about_the_dance(data):
    posts = [{"site_URL": u} for u in ("http://tanzblog.example", "https://reisen.example", "https://tanzblog.example/")]
    http = client({WP: j({"posts": posts}),
                   "https://tanzblog.example/feed": rss(), "https://tanzblog.example/": page(title="Tanzblog", feed="https://tanzblog.example/feed"),
                   "https://reisen.example/feed": rss(title="Urlaub {i}"), "https://reisen.example/": page(title="Reisen", feed="https://reisen.example/feed")})
    [found] = d.media(http, data)
    assert (found.kind, found.name, found.url) == ("blog", "Tanzblog", "https://tanzblog.example/feed")


def test_broken_directories_count_as_no_hits(data):
    assert list(d.media(client({ITUNES: b"<html>", TAG: j({"error": "x"}), BSKY: b"", WP: b"[]"}), data)) == []


@pytest.mark.parametrize("body,links,legal", [
    ("West Coast Swing in Linz, Österreich. Keine Tanzschule wie jede andere.", '<a href="/impressum">I</a>', True),
    ("West Coast Swing in Linz, Österreich. Workshop: 49 €", "", False),
    ("West Coast Swing in Linz, Österreich. Volkshochschule", "", False)])
def test_signs_of_business_go_to_the_model_with_the_legal_form(body, links, legal):
    seen = []

    def judge(found, review):
        seen.append(review)
        return "reject", "kommerziell"

    http = client({"https://wcs.example/impressum": page(body="Muster Tanz GbR, Linz, Telefon 123"), "https://wcs.example/": page(body=body, links=links)})
    result = r.check(cand(kind="community", url="https://wcs.example/", region="Linz"), http, judge, {"Linz"}, [], TODAY)
    assert result.verdict == "reject" and bool(seen[0].legal) == legal
    assert not legal or "Muster Tanz GbR" in seen[0].legal[0]


def test_broken_imprint_does_not_stop_the_review():

    def get(request):
        if request.url.path == "/impressum":
            raise httpx.ConnectError("weg")
        return httpx.Response(200, content=page(body="West Coast Swing in Linz, Österreich", links='<a href="/impressum">I</a>'))

    http = httpx.Client(transport=httpx.MockTransport(get))
    assert r.check(cand(kind="community", url="https://wcs.example/", region="Linz"), http, None, {"Linz"}, [], TODAY).verdict == "ok"


def test_model_gets_rule_and_legal_form():
    asked = []

    class Spy(Copilot):
        def ask(self, text):
            asked.append(text)
            return '{"verdict": "reject", "reason": "x"}'

    Spy().judge(cand(), r.Review("borderline", legal=["Muster GbR"]))
    assert "Muster GbR" in asked[0] and "auch wenn sie nur West Coast Swing unterrichten" in JUDGE_TASK


def test_waiting_medium_keeps_its_place_taken():
    assert [d._pool(x) for x in (cand(kind="blog"), cand(kind="podcast"), cand(kind="community"), cand(kind="community", site_kind="dancer"),
                                 replace(cand(), kind="youtube"))] == ["media", "media", "sites", "persons", "persons"]
