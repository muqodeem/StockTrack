"""Drive the whole demo story in a real browser and save screenshots to docs/screenshots.

Start the server first (it must serve the built frontend):
    cd backend && uvicorn stocktrack.main:app --port 8000
Then:
    python scripts/e2e_screens.py [--base http://localhost:8000]

The data is reset first. Chat uses whichever model key the server has.
"""
import re
import argparse
import json
from pathlib import Path
import urllib.request

from playwright.sync_api import Page, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "screenshots"


def persona(page: Page, pid: str) -> None:
    page.get_by_label("Acting as").select_option(pid)
    page.wait_for_timeout(900)


def shot(page: Page, name: str, full: bool = False) -> None:
    page.wait_for_timeout(500)
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=full)
    print("saved", name)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    base = ap.parse_args().base
    OUT.mkdir(parents=True, exist_ok=True)
    urllib.request.urlopen(urllib.request.Request(base + "/api/admin/reset", method="POST"), timeout=120)
    urllib.request.urlopen(base + "/api/impact", timeout=120)  # warm the replay

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script("localStorage.clear()")

        # 1. The homepage, then the agent's inbox as the network coordinator sees it.
        page.goto(base + "/")
        page.wait_for_timeout(2600)
        shot(page, "00-home")
        page.goto(base + "/app")
        persona(page, "ngozi")
        expect(page.get_by_text("Move 49 amps of Oxytocin")).to_be_visible(timeout=15000)
        page.wait_for_timeout(1500)  # map tiles
        shot(page, "01-overview")

        # 2. Why Maryland and not the others.
        page.get_by_role("button", name="Why not the other").first.click()
        page.get_by_text("facilities ruled out").click()
        page.wait_for_timeout(600)
        shot(page, "02-match")
        page.get_by_role("button", name="Close").click()

        # 3. Staff talk to the agent the way they talk in the WhatsApp group.
        page.goto(base + "/app/chat")
        persona(page, "bisi")
        box = page.get_by_label("Message")
        box.fill("Gave labour ward 20 oxy amp this morning. OPD ask for malaria test kit 10 but we no get.")
        box.press("Enter")
        expect(page.get_by_role("button", name="Confirm").first).to_be_visible(timeout=90000)
        box.fill("How far, who get oxytocin wey fit help us?")
        box.press("Enter")
        page.wait_for_timeout(1000)
        expect(page.locator(".bubble.agent .faint")).to_have_count(0, timeout=90000)
        shot(page, "03-chat")
        confirm = page.get_by_role("button", name="Confirm", exact=True)
        for _ in range(10):
            if confirm.count() == 0:
                break
            confirm.first.click()
            page.wait_for_timeout(900)
        page.get_by_role("button", name="Send the sample bin card").first.click()
        expect(page.get_by_text("don't add up").or_(page.get_by_text("balances add up"))).to_be_visible(timeout=120000)
        page.locator(".chat-log").evaluate("e => e.scrollTop = e.scrollHeight")
        shot(page, "04-bincard")

        # 4. Maryland's pharmacist verifies and approves: the stock is reserved at once.
        page.goto(base + "/app")
        persona(page, "kemi")
        docket = page.locator("article.docket", has_text=re.compile(r"Move \d+ amps of Oxytocin"))
        docket.get_by_role("button", name="Approve and reserve").click()
        expect(docket.get_by_text("Approved")).to_be_visible()
        shot(page, "05-approved")

        # 5. The rider can't leave without confirming the cold box.
        page.goto(base + "/app/transfers")
        persona(page, "musa")
        card = page.locator("article", has_text="Oxytocin").first
        shot(page, "06-coldbox")
        card.get_by_label("Cold box packed").check()
        card.get_by_role("button", name="Collected, on the road").click()
        expect(card.get_by_text("On the road").first).to_be_visible()

        # 6. No signal at Ikorodu: the receipt is saved on the phone, then syncs exactly once.
        persona(page, "bisi")
        page.get_by_label("Work offline").check()
        card = page.locator("article", has_text="Oxytocin").first
        card.get_by_role("button", name="Confirm receipt").click()
        expect(page.get_by_text("Receipt saved on this device", exact=True)).to_be_visible()
        shot(page, "07-offline")
        page.get_by_role("button", name="Reconnect and sync").click()
        expect(page.get_by_text("Synced:").first).to_be_visible(timeout=15000)
        page.get_by_role("button", name="All").click()
        page.wait_for_timeout(800)
        shot(page, "08-completed")

        # 7. The store, the replay, and the proof that the ledger balances.
        page.goto(base + "/app/store")
        page.wait_for_timeout(1200)
        page.locator("tr.clickable", has_text="Oxytocin").click()
        shot(page, "09-store")
        page.goto(base + "/app/impact")
        expect(page.get_by_text("The trade-off we report")).to_be_visible(timeout=60000)
        shot(page, "10-impact")
        page.goto(base + "/app/audit")
        expect(page.get_by_text("Every unit of stock is accounted for")).to_be_visible()
        shot(page, "11-audit")

        # 8. On a phone.
        m = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2).new_page()
        m.goto(base + "/app")
        m.wait_for_timeout(2500)
        m.screenshot(path=str(OUT / "12-mobile.png"))
        print("saved 12-mobile")

        verify = json.loads(urllib.request.urlopen(base + "/api/ledger/verify").read())
        print("ledger:", verify)
        print("page errors:", errors or "none")
        browser.close()


if __name__ == "__main__":
    main()
