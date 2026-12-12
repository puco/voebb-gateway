"""Games page: title search over the index, one card per title with every place (docs/GAMES.md)."""

from __future__ import annotations

import time

from gateway.games import fold, group_titles, in_scope
from voebb import Copy, Format, ItemDetail, SearchResult

from .test_web import login, web_client

WASSERTURM = "Pankow: Bibliothek am Wasserturm"
KIJUBI = "ZLB: Kinder- und Jugendbibliothek mit Lernzentrum"
AGB = "ZLB: Amerika-Gedenkbibliothek (AGB)"
KIJUBI_SCOPE = "ZLB Kinder- und Jugendbibliothek"  # search scopes are spelled differently


def test_fold_ignores_case_and_accents():
    assert fold("Pokémon  Karmesin") == "pokemon karmesin"
    assert in_scope(AGB, "ZLB Zentral- und Landesbibliothek")  # the scope covers the AGB
    assert in_scope(KIJUBI, KIJUBI_SCOPE)
    assert not in_scope(AGB, KIJUBI_SCOPE) and not in_scope(AGB, WASSERTURM)


def _game(item_id, branch, available, title="Mario Kart 8 Deluxe"):
    return {
        "item_id": item_id,
        "title": title,
        "platform": "switch",
        "platform_label": "Nintendo Switch",
        "year": "2017",
        "ean": "",
        "available_at": [branch] if available else [],
        "branches": [
            {"branch": branch, "short": branch[-12:], "available": available, "availability": ""}
        ],
    }


def test_same_title_in_two_records_is_one_card_with_both_places():
    groups = group_titles(
        [
            _game("AK1", WASSERTURM, False),
            _game("AK2", KIJUBI, True),
            _game("AK3", AGB, False, "Zelda"),
        ]
    )
    mario = next(g for g in groups if g["title"].startswith("Mario"))
    assert mario["item_ids"] == ["AK1", "AK2"] and len(mario["places"]) == 2
    assert mario["item_id"] == "AK2"  # link and wish the record that is on a shelf
    assert mario["places"][0]["available"]  # on the shelf first
    assert groups[0] is mario  # available titles first


def _index(web, rows_by_branch):
    games = web.app.state.games  # type: ignore[attr-defined]
    for branch, rows in rows_by_branch.items():
        web.portal.call(games.store.games_upsert, branch, rows, time.time())  # type: ignore[attr-defined]
        web.portal.call(games.store.game_scan_started, branch, time.time())  # type: ignore[attr-defined]
        finished = games.store.game_scan_finished(branch, hits=len(rows), complete=True)
        web.portal.call(lambda f=finished: f)  # type: ignore[attr-defined]


def test_games_search_filters_the_index_and_shows_sections(tmp_path):
    with web_client(tmp_path, preferred_branches="Wasserturm,KiJuBi") as web:
        row = {"title": "Pokémon Karmesin", "platform": "switch", "availability": ""}
        _index(
            web,
            {
                WASSERTURM: [
                    {**row, "item_id": "AKP1", "available": False},
                    {"item_id": "AKN", "title": "Neva", "platform": "switch", "available": True},
                ],
                KIJUBI: [{**row, "item_id": "AKP2", "available": True}],
            },
        )
        service = web.app.state.service  # type: ignore[attr-defined]
        page_p2 = ItemDetail(
            item_id="AKP2",
            title="Pokémon Karmesin",
            copies=(
                Copy(
                    branch=KIJUBI, shelf_mark="Kon Switch POKE", location="Freihand", available=True
                ),
                Copy(
                    branch=KIJUBI, shelf_mark="Kon Switch POKE", location="Magazin", available=False
                ),
                Copy(branch=WASSERTURM, shelf_mark="X", available=False),
            ),
        )
        web.portal.call(lambda: service.store.cache_put("item:AKP2", page_p2, 1))  # stale is fine
        login(web, "/web/games")
        before = {k: dict(f.calls) for k, f in web.fakes.items()}  # type: ignore[attr-defined]
        page = web.get("/web/games", params={"q": "pokemon", "all": "1"}).text
        assert {k: dict(f.calls) for k, f in web.fakes.items()} == before  # 0 requests
        assert "Neva" not in page and page.count('class="loan game') == 1  # one card, two records
        assert "Freihand" in page and "Magazin" in page and "Kon Switch POKE" in page
        assert 'href="/web/item/AKP1"' in page  # the other record's place links to it

        page = web.get("/web/games", params={"q": "Zelda"}).text
        assert "No game in the index matches" in page and "live=1" in page


def test_games_live_search_when_the_index_has_nothing(tmp_path):
    with web_client(tmp_path, preferred_branches="Wasserturm") as web:
        _index(web, {WASSERTURM: []})
        asked = []

        async def search(query, formats=None, limit=20, **kw):
            asked.append((query, formats))
            return [
                SearchResult(
                    1,
                    "Zelda : Tears of the Kingdom [Nintendo Switch]",
                    "AKZ",
                    media_type="Konsolenspiel",
                    available=True,
                    availability="Verfügbar",
                )
            ]

        async def get_item(item_id):
            return ItemDetail(
                item_id=item_id,
                title="Zelda",
                copies=(
                    Copy(
                        branch=AGB,
                        shelf_mark="Kon Switch ZELD",
                        location="Freihand",
                        available=True,
                    ),
                ),
            )

        for fake in web.fakes.values():  # type: ignore[attr-defined]
            fake.search, fake.get_item = search, get_item
        login(web, "/web/games")
        page = web.get("/web/games", params={"q": "zelda", "live": "1"}).text
        assert asked == [("zelda", [Format.CONSOLE_GAME])]
        assert "Tears of the Kingdom" in page and "Kon Switch ZELD" in page and "AGB" in page
        web.get("/web/games", params={"q": "zelda", "live": "1"})
        assert len(asked) == 1  # cached
