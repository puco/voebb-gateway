"""Walk the live site and dump each page + its form controls.

A discovery aid for writing parsers and refreshing fixtures - not part of the
package. Every request goes through the same Throttle as production, and the
script prints how many requests it used.

    uv run python scripts/trace.py search "Kafka Verwandlung" --out /tmp/trace
    uv run python scripts/trace.py item AK03318824 --out /tmp/trace
    VOEBB_CARD_NUMBER=... VOEBB_PASSWORD=... uv run python scripts/trace.py account --out /tmp/trace
    # order flow up to (never through) the final confirmation; --click names each next step
    VOEBB_CARD_NUMBER=... VOEBB_PASSWORD=... uv run python scripts/trace.py order AK03318824 \
        --click Bestellen/Vormerken --select '$Select=...' --click Weiter --out /tmp/trace

Account pages contain personal data. Anonymise them (see
tests/fixtures/adis/README.md) before copying anything into the repo.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from pathlib import Path

from voebb import Throttle
from voebb.session import SCREEN_ACCOUNT, SCREEN_LOANS, AdisSession, attr, item_url


def dump(session: AdisSession, out: Path, step: str) -> None:
    page = session.page
    if page is None:
        raise SystemExit(f"{step}: no page loaded")
    (out / f"{step}.html").write_text(page.html, encoding="utf-8")
    print(f"\n===== {step} =====")
    print("url    :", page.url)
    print("screen :", page.screen_name or "?", "| title:", page.title)
    print("logged :", page.is_logged_in, "| login form:", page.has_login_form)
    if session.form:
        print("action :", session.form.action)
        hidden = {k: v[:40] for k, v in session.form.fields.items()}
        print("fields :", hidden)
    for el in page.soup.select("form input"):
        if attr(el, "type", "text").lower() not in ("hidden",):
            print(
                f"  input type={el.get('type')} name={el.get('name')!r} value={str(el.get('value'))[:40]!r}"
            )
    for link in page.soup.select("a[fld], a[data-fld]"):
        print(
            f"  link fld={link.get('fld') or link.get('data-fld')!r} text={link.get_text(strip=True)[:50]!r}"
        )
    for table in page.soup.find_all("table"):
        heads = [th.get_text(" ", strip=True) for th in table.find_all("th")][:10]
        print(f"  table id={table.get('id')!r} class={table.get('class')} headers={heads}")


# Labels that may place the order. The trace never clicks them: it stops in front of them.
FINAL = re.compile(r"(?i)bestätig|abschicken|absenden|verbindlich|kostenpflichtig|^ok$|^ja$")


def _credentials() -> tuple[str, str]:
    card, password = os.environ.get("VOEBB_CARD_NUMBER"), os.environ.get("VOEBB_PASSWORD")
    if not card or not password:
        raise SystemExit("set VOEBB_CARD_NUMBER and VOEBB_PASSWORD")
    return card, password


async def trace_order(session: AdisSession, args: argparse.Namespace) -> None:
    """Item page -> the clicks given with --click (login when asked) -> stop. Never clicks a
    control that looks like the final confirmation (FINAL); without --click it only opens
    the item page."""
    if not args.arg:
        raise SystemExit("order needs an item id")
    await session.get(item_url(args.arg))
    dump(session, args.out, "01-item")
    selects = [s.split("=", 1) for s in args.select]
    for step, label in enumerate(args.click, start=2):
        page = session.page
        assert page is not None
        if FINAL.search(label):
            raise SystemExit(f"refusing to click {label!r}: it may place the order")
        if selects and session.form is not None:
            for name, value in selects:
                session.form.fields[name] = value
            selects = []
        if button := page.find_submit(label):
            await session.submit({attr(button, "name"): label}, idempotent=False)
        elif link := page.find_link(label):
            await session.submit(page.action_for(link), idempotent=False)
        else:
            raise SystemExit(f"no link or button {label!r} on this page")
        dump(session, args.out, f"{step:02d}-{label[:20].replace(' ', '_').replace('/', '_')}")
        if session.page is not None and session.page.has_login_form:
            card, password = _credentials()
            await session.submit(
                {"L#AUSW": card, "LPASSW": password, "LLOGIN": "Anmelden"}, idempotent=False
            )
            dump(session, args.out, f"{step:02d}b-after-login")
    page = session.page
    if page is not None:
        left = [attr(b, "value") for b in page.soup.select("input[type=submit]")]
        print("\nstopped here. buttons on this page:", left)


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("flow", choices=["search", "item", "account", "browse", "order"])
    parser.add_argument("arg", nargs="?", default="")
    parser.add_argument("--out", type=Path, default=Path("trace"))
    parser.add_argument(
        "--scope", default="", help="search: branch/scope from the start page's dropdown"
    )
    parser.add_argument(
        "--click",
        action="append",
        default=[],
        help="browse/item/order: link text or button label to click, in order (repeatable)",
    )
    parser.add_argument(
        "--select",
        action="append",
        default=[],
        help="order: NAME=VALUE set on the form before the next --click (repeatable)",
    )
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    throttle = Throttle(min_interval=3, jitter=1, daily_budget=40)
    contact = os.environ.get("VOEBB_CONTACT", "")
    user_agent = f"voebb-gateway-trace/0.1 (personal use{f'; {contact}' if contact else ''})"
    session = AdisSession(throttle, user_agent=user_agent)
    try:
        if args.flow == "search":
            await session.start()
            dump(session, args.out, "01-start")
            controls = {"$Autosuggest": args.arg or "Kafka", "$Button": "Suchen"}
            if args.scope:
                controls["$Select"] = args.scope
            await session.submit(controls)
            dump(session, args.out, "02-results")
        elif args.flow == "browse":  # e.g. browse --click Neuerwerbungen
            await session.start()
            dump(session, args.out, "01-start")
            for step, label in enumerate(args.click, start=2):
                page = session.page
                assert page is not None
                if button := page.find_submit(label):
                    await session.submit({attr(button, "name"): label})
                elif link := page.find_link(label):
                    await session.click(link)
                else:
                    raise SystemExit(f"no link or button {label!r} on this page")
                dump(session, args.out, f"{step:02d}-{label[:20].replace(' ', '_')}")
        elif args.flow == "order":
            await trace_order(session, args)
        elif args.flow == "item":
            if not args.arg:
                raise SystemExit("item needs an id, e.g. AK03318824 (see search results)")
            await session.get(item_url(args.arg))
            dump(session, args.out, "01-item")
            # read-only links only, e.g. a series' volume list:
            #   item AK04259401 --click "Sortierung nach Erscheinungsverlauf"
            for step, label in enumerate(args.click, start=2):
                page = session.page
                assert page is not None
                if not (link := page.find_link(label)):
                    raise SystemExit(f"no link {label!r} on this page")
                await session.click(link)
                dump(session, args.out, f"{step:02d}-{label[:20].replace(' ', '_')}")
        else:
            card, password = os.environ.get("VOEBB_CARD_NUMBER"), os.environ.get("VOEBB_PASSWORD")
            if not card or not password:
                raise SystemExit("set VOEBB_CARD_NUMBER and VOEBB_PASSWORD")
            await session.start()
            dump(session, args.out, "01-start")
            await session.navigate(SCREEN_ACCOUNT)
            dump(session, args.out, "02-login-form")
            await session.submit(
                {"L#AUSW": card, "LPASSW": password, "LLOGIN": "Anmelden"}, idempotent=False
            )
            dump(session, args.out, "03-after-login")
            await session.navigate(SCREEN_LOANS)
            dump(session, args.out, "04-loans")
            # Explore further screens here, e.g. reservations ('Vormerkungen') or fees
            # ('Gebührenkonto'): find their link with page.find_link(...) and session.click(link).
    finally:
        await session.aclose()
        print(f"\nrequests sent: {throttle.stats().used}  ->  pages saved to {args.out}/")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
