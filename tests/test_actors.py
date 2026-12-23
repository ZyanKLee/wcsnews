from pathlib import Path

import pytest

from wcsnews.actors import Actor, Actors, Address, address_for, slug_for

UC = "UC" + "a" * 22
SITE = 'name = "WCS Linz"\nlisted = true\nregion = "Linz"\nkind = "community"\ndescription = "Stammtisch."\n\n' \
       '[[address]]\nkey = "seite"\ntype = "page"\nurl = "https://wcs-linz.example/"\n'
FEED = '\n[[address]]\nkey = "blog"\ntype = "feed"\nurl = "https://wcs-linz.example/feed"\nkind = "news"\n'


def folder(data: Path, **files: str) -> Path:
    (data / "akteure").mkdir(exist_ok=True)
    for name, text in files.items():
        (data / "akteure" / f"{name.replace('_', '-')}.toml").write_text(text, encoding="utf-8")
    return data


@pytest.mark.parametrize("name,slug", [
    ("West Coast Swing Karlsruhe e.V.", "wcs-karlsruhe"), ("Jérôme Speck", "jerome-speck"), ("Lea Hörner", "lea-hoerner"),
    ("West-Coast-Swing.Net", "wcs-net"), ("PSV Worms e.V. – West Coast Swing", "psv-worms-wcs"), ("West Coast Swing Dresden 🏳️‍🌈 🇪🇺", "wcs-dresden"),
])
def test_slug(name, slug):
    assert slug_for(name) == slug


@pytest.mark.parametrize("old,new,message", [
    ('listed = true', 'listed = "ja"', "Typ"), ('region = "Linz"\n', "", "Ort"), ('description = "Stammtisch."\n', "", "Beschreibung"),
    ('kind = "community"', 'kind = "schule"', "Art"), ('"page"', '"seite"', "Art der Adresse"), ("https://wcs", "http://wcs", "https"),
    ('name = "WCS Linz"\n', "", "Name"), ('kind = "news"', 'kind = "quatsch"', "kind"), ('kind = "news"', 'art = "news"', "unbekannte Felder"),
    ('key = "blog"', 'key = "seite"', "doppelt"), ("[[address]]\nkey", "[[adress]]\nkey", "unbekannte Felder"), ("name = ", "name ", "wcs-linz.toml"),
])
def test_every_broken_file_is_refused_with_its_path(tmp_path, old, new, message):
    text = (SITE + FEED).replace(old, new)
    with pytest.raises(ValueError, match="wcs-linz.toml") as error:
        Actors(folder(tmp_path, wcs_linz=text))
    assert message in str(error.value)


def test_same_address_or_name_twice_is_refused(tmp_path):
    with pytest.raises(ValueError, match="doppelt"):
        Actors(folder(tmp_path, a=SITE, b=SITE.replace("WCS Linz", "Anders").replace("https://wcs", "https://www.wcs")))
    with pytest.raises(ValueError, match="heißen beide"):
        Actors(folder(tmp_path, b=SITE.replace("wcs-linz.example", "b.example")))


def test_views_show_each_reader_its_part(tmp_path):
    video = f'name = "Kanal"\n\n[[address]]\nkey = "youtube"\ntype = "youtube"\nyoutube = "{UC}"\n'
    insta = SITE.replace("WCS Linz", "Anna Muster").replace("https://wcs-linz.example/", "https://www.instagram.com/anna/").replace('"page"', '"profile"')
    actors = Actors(folder(tmp_path, wcs_linz=SITE + FEED, kanal=video, anna_muster=insta))
    assert [s["name"] for s in actors.collection()] == ["Anna Muster", "WCS Linz"]
    assert [p["url"] for p in actors.pages()] == ["https://wcs-linz.example/"]  # Instagram lässt sich nicht prüfen
    assert [(f["actor"], f["address"], f["kind"]) for f in actors.feeds()] == [("kanal", "youtube", "video"), ("wcs-linz", "blog", "news")]


def test_local_calendars_come_first_then_the_rank_decides(tmp_path):
    def calendar(name, role, rank):
        return f'name = "{name}"\nregion = "Linz"\n[[address]]\nkey = "kalender"\ntype = "calendar"\nurl = "https://{name}.example/"\nrole = "{role}"\nformat = "ical"\n{rank}'
    actors = Actors(folder(tmp_path, a=calendar("a", "fallback", "rank = 1"), b=calendar("b", "local", ""), c=calendar("c", "local", "rank = 2")))
    assert [c["actor"] for c in actors.calendars()] == ["c", "b", "a"]


def test_owner_by_name_or_domain_of_the_page(tmp_path):
    actors = Actors(folder(tmp_path, wcs_linz=SITE))
    assert actors.owner("West Coast Swing Linz") == actors.owner("Blog", "https://www.wcs-linz.example/rss") == "wcs-linz"
    assert actors.owner("Fremd", "https://fremd.example/") == "" and actors.find("wcs-linz") == "wcs-linz"


def test_extending_keeps_everything_and_finds_a_free_key(tmp_path):
    actors = Actors(folder(tmp_path, wcs_linz=SITE + FEED))
    (tmp_path / "items.json").write_text('{"items": [{"actor": "wcs-linz", "address": "blog-2"}]}')
    new = actors.extended("wcs-linz", [Address("blog", "feed", {"url": "https://social.example/l.rss", "kind": "news"})])
    assert [a.key for a in new.addresses] == ["seite", "blog", "blog-3"]  # blog-2 trug einmal eine entfernte Adresse
    actors.save(new)
    assert Actors(tmp_path).get("wcs-linz") == new
    with pytest.raises(ValueError, match="schon bekannt"):
        actors.extended("wcs-linz", [address_for("https://wcs-linz.example")])


def test_new_actor_gets_a_free_id(tmp_path):
    actors = Actors(folder(tmp_path, wcs_linz=SITE))
    assert actors.extended("", [address_for("https://x.example/")], name="WCS Linz e.V.").id == "wcs-linz-2"


def test_removing_addresses_leaves_the_collection_and_finally_deletes(tmp_path):
    actors = Actors(folder(tmp_path, wcs_linz=SITE + FEED))
    assert actors.without("wcs-linz", "blog").listed
    actors.remove_address("wcs-linz", "seite")
    assert not Actors(tmp_path).get("wcs-linz").listed and len(actors.feeds()) == 1
    actors.remove_address("wcs-linz", "blog")
    assert list(Actors(tmp_path)) == [] and not list((tmp_path / "akteure").iterdir())


def test_page_wins_over_profile_as_link():
    actor = Actor("a", "A", addresses=(address_for("https://www.instagram.com/a/"), address_for("https://a.example/")))
    assert actor.link == "https://a.example/" and [a.key for a in actor.addresses] == ["instagram", "seite"]


def test_shipped_files_survive_being_rewritten(tmp_path):
    for actor in Actors(Path(__file__).parent.parent / "data"):
        actors = Actors(folder(tmp_path, **{actor.id: actor.render()}))
        assert actors.get(actor.id) == actor


def test_collection_links_what_visitors_can_use(tmp_path):
    calendar = '\n[[address]]\nkey = "{0}"\ntype = "calendar"\nurl = "https://wcs-linz.example/{0}"\nrole = "fallback"\nformat = "{1}"\n'
    video = f'\n[[address]]\nkey = "youtube"\ntype = "youtube"\nyoutube = "{UC}"\n'
    text = SITE + FEED + video + calendar.format("ics", "ical") + calendar.format("api", "fomo")
    [entry] = Actors(folder(tmp_path, wcs_linz=text)).collection()
    assert entry["links"] == [("Feed (RSS)", "https://wcs-linz.example/feed"), ("YouTube", f"https://www.youtube.com/channel/{UC}"),
                              ("Kalender (iCal)", "https://wcs-linz.example/ics")]  # die Schnittstelle für Programme fehlt


FESTIVAL = f'name = "WCS Festival"\nregion = "Düsseldorf"\n\n[[address]]\nkey = "youtube"\ntype = "youtube"\nyoutube = "{UC}"\n'


@pytest.mark.parametrize("name,region,expected", [
    ("Westcoast Swing Festival", "München", ""), ("Westcoast Swing Festival", "", ""),  # anderer Veranstalter
    ("WCS-Festival", "", "wcs-festival"), ("West Coast Swing Festival", "Düsseldorf", "wcs-festival"),
    ("WCS Linz", "Wels", "wcs-linz"),  # der Name nennt den Ort schon
])
def test_a_common_name_alone_proves_nothing(tmp_path, name, region, expected):
    actors = Actors(folder(tmp_path, wcs_festival=FESTIVAL, wcs_linz=SITE))
    assert actors.owner(name, "https://www.fremd.example/", region=region) == expected


def test_a_second_actor_of_that_name_is_told_apart_by_its_place(tmp_path):
    actors = Actors(folder(tmp_path, wcs_festival=FESTIVAL))
    page = [Address("seite", "page", {"url": "https://www.fremd.example/"})]
    assert actors.extended("", page, name="Westcoast Swing Festival", region="München").id == "wcs-festival-muenchen"
    assert actors.extended("", page, name="Westcoast Swing Festival").id == "wcs-festival-2"
