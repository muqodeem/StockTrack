"""Record the StockTrack demo in a real browser, one scene per narration line.

Writes raw.webm plus timeline.json: each scene's start/end in video seconds, and the
waits (model thinking) to cut out afterwards.
"""
import json, re, sys, time, shutil, subprocess, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

BASE = "http://localhost:8000"
HERE = Path(__file__).parent
VOICE = HERE / "voice"
W, H = 1600, 900

CURSOR = """
(() => {
  const put = () => {
    if (document.getElementById('__cur')) return;
    const c = document.createElement('div'); c.id = '__cur';
    const p = JSON.parse(sessionStorage.getItem('__cur') || '[800,450]');
    c.style.cssText = `position:fixed;left:${p[0]}px;top:${p[1]}px;width:22px;height:22px;margin:-3px 0 0 -3px;z-index:2147483647;pointer-events:none;transition:transform .12s`;
    c.innerHTML = '<svg width="22" height="22" viewBox="0 0 22 22"><path d="M3 2l14 9-6.2 1.2L7.4 19z" fill="#14262A" stroke="white" stroke-width="1.6" stroke-linejoin="round"/></svg>';
    document.documentElement.appendChild(c);
    addEventListener('mousemove', e => { c.style.left = e.clientX + 'px'; c.style.top = e.clientY + 'px';
      sessionStorage.setItem('__cur', JSON.stringify([e.clientX, e.clientY])); }, true);
    addEventListener('mousedown', e => { c.style.transform = 'scale(.8)';
      const r = document.createElement('div');
      r.style.cssText = `position:fixed;left:${e.clientX-18}px;top:${e.clientY-18}px;width:36px;height:36px;border-radius:50%;border:2px solid #0A6B4B;z-index:2147483646;pointer-events:none;transition:all .45s ease-out;opacity:.9`;
      document.documentElement.appendChild(r);
      requestAnimationFrame(() => { r.style.transform = 'scale(1.8)'; r.style.opacity = '0'; });
      setTimeout(() => r.remove(), 500); }, true);
    addEventListener('mouseup', () => { c.style.transform = ''; }, true);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', put); else put();
})();
"""


def dur(name):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                   "-of", "csv=p=0", str(VOICE / f"{name}.mp3")])
    return float(out)


def main():
    vids = HERE / "rawvid"
    shutil.rmtree(vids, ignore_errors=True)
    urllib.request.urlopen(urllib.request.Request(BASE + "/api/admin/reset", method="POST"), timeout=180)
    urllib.request.urlopen(BASE + "/api/impact", timeout=180)
    timeline = {"scenes": [], "cuts": []}

    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": W, "height": H}, record_video_dir=str(vids),
                            record_video_size={"width": W, "height": H})
        ctx.add_init_script(CURSOR)
        pg = ctx.new_page()
        t0 = time.monotonic()
        now = lambda: time.monotonic() - t0
        pos = [W / 2, H / 2]
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))

        def glide(x, y, ms=480):
            n = max(8, ms // 16)
            sx, sy = pos
            for i in range(1, n + 1):
                t = i / n
                e = t * t * (3 - 2 * t)
                pg.mouse.move(sx + (x - sx) * e, sy + (y - sy) * e)
                pg.wait_for_timeout(14)
            pos[:] = [x, y]

        def to(loc, ms=480):
            loc.scroll_into_view_if_needed()
            bb = loc.bounding_box()
            glide(bb["x"] + min(bb["width"] / 2, 60), bb["y"] + bb["height"] / 2, ms)

        def click(loc, pause=250):
            to(loc)
            pg.wait_for_timeout(pause)
            loc.click()

        def nav(href):
            click(pg.locator(f"nav.nav a[href='{href}']").first)
            pg.wait_for_timeout(700)

        def persona(pid):
            sel = pg.get_by_label("Acting as")
            to(sel)
            pg.wait_for_timeout(300)
            sel.select_option(pid)
            pg.wait_for_timeout(800)

        def scroll(dy, steps=30):
            for _ in range(steps):
                pg.mouse.wheel(0, dy / steps)
                pg.wait_for_timeout(20)

        class Scene:
            def __init__(self, name): self.name, self.need = name, dur(name) + 0.7
            def __enter__(self):
                self.start = now(); self.cut = 0.0; print("scene", self.name, round(self.start, 1)); return self
            def wait(self, fn):
                """Run a slow step (a model call); the dead time is cut from the video."""
                a = now(); fn(); bb = now()
                if bb - a > 2.0:
                    timeline["cuts"].append([a + 0.8, bb - 0.4]); self.cut += (bb - 0.4) - (a + 0.8)
            def hold(self, extra=0.0):
                left = self.need + extra - (now() - self.start - self.cut)
                if left > 0: pg.wait_for_timeout(int(left * 1000))
            def __exit__(self, *a):
                self.hold()
                timeline["scenes"].append({"name": self.name, "start": self.start, "end": now()})

        # 1 Hook: the homepage.
        pg.goto(BASE + "/")
        pg.wait_for_timeout(1500)
        with Scene("hook") as s:
            pg.wait_for_timeout(5000)
            scroll(700, 60)
            pg.wait_for_timeout(5500)
            scroll(700, 60)
            pg.wait_for_timeout(4000)
            scroll(-1400, 40)

        # 2 Ngozi, the coordinator: the match and its working.
        pg.goto(BASE + "/app")
        pg.evaluate("localStorage.clear()")
        pg.get_by_label("Acting as").select_option("ngozi")
        expect(pg.get_by_text(re.compile(r"Move \d+ amps of Oxytocin")).first).to_be_visible(timeout=20000)
        pg.wait_for_timeout(1500)
        with Scene("coord") as s:
            pg.wait_for_timeout(2200)
            docket = pg.locator("article.docket", has_text=re.compile(r"Move \d+ amps of Oxytocin")).first
            to(docket.locator("h3, h2").first)
            pg.wait_for_timeout(1600)
            click(docket.get_by_role("button", name="Why not the other").first)
            pg.wait_for_timeout(1500)
            click(pg.get_by_text("facilities ruled out"))
            pg.wait_for_timeout(1000)
            s.hold(-1.2)
            click(pg.get_by_role("button", name="Close"))

        # 3 Bisi's store.
        with Scene("store") as s:
            persona("bisi")
            nav("/app/store")
            glide(520, 250, 700)
            pg.wait_for_timeout(1200)

        # 4 Chat in Pidgin.
        with Scene("chat") as s:
            nav("/app/chat")
            box = pg.get_by_label("Message")
            click(box)
            box.press_sequentially("Gave labour ward 20 oxy amp this morning. OPD ask for malaria test kit 10 but we no get.", delay=18)
            box.press("Enter")
            s.wait(lambda: expect(pg.get_by_role("button", name="Confirm").first).to_be_visible(timeout=120000))
            pg.wait_for_timeout(900)
            confirm = pg.get_by_role("button", name="Confirm", exact=True)
            for _ in range(6):
                if confirm.count() == 0: break
                click(confirm.first)
                pg.wait_for_timeout(600)

        # 5 Bin card photo.
        with Scene("bincard") as s:
            click(pg.get_by_role("button", name="Send the sample bin card").first)
            s.wait(lambda: expect(pg.get_by_text("don't add up").or_(pg.get_by_text("balances add up")).first).to_be_visible(timeout=180000))
            pg.locator(".chat-log").evaluate("e => e.scrollTo({top: e.scrollHeight, behavior: 'smooth'})")
            pg.wait_for_timeout(1500)

        # 6 Kemi at Maryland: the agent asked her first.
        with Scene("kemi") as s:
            persona("kemi")
            pg.wait_for_timeout(600)
            bubble = pg.locator(".bubble", has_text="Oxytocin", has=pg.get_by_role("button", name="Approve and reserve")).last
            bubble.scroll_into_view_if_needed()
            pg.wait_for_timeout(300)
            to(bubble, 800)
            pg.wait_for_timeout(3200)
            click(bubble.get_by_role("button", name="Approve and reserve"))
            expect(pg.get_by_text("Approved. The units are reserved").first).to_be_visible(timeout=20000)
            pg.locator(".chat-log").evaluate("e => e.scrollTo({top: e.scrollHeight, behavior: 'smooth'})")

        # 7 Musa the rider: cold box first.
        with Scene("rider") as s:
            persona("musa")
            nav("/app/transfers")
            card = pg.locator("article", has_text="Oxytocin").first
            pg.wait_for_timeout(500)
            click(card.get_by_label("Cold box packed"))
            pg.wait_for_timeout(400)
            click(card.get_by_role("button", name="Collected, on the road"))
            expect(card.get_by_text("On the road").first).to_be_visible()

        # 8 Offline receipt at Ikorodu.
        with Scene("offline") as s:
            persona("bisi")
            click(pg.get_by_label("Work offline"))
            pg.wait_for_timeout(300)
            card = pg.locator("article", has_text="Oxytocin").first
            click(card.get_by_role("button", name="Confirm receipt"))
            expect(pg.get_by_text("Receipt saved on this device", exact=True)).to_be_visible()
            pg.wait_for_timeout(1300)
            click(pg.get_by_role("button", name="Reconnect and sync"))
            expect(pg.get_by_text("Synced:").first).to_be_visible(timeout=15000)
            pg.wait_for_timeout(500)
            click(pg.get_by_role("button", name="All"))

        # 9 Impact.
        with Scene("impact") as s:
            nav("/app/impact")
            expect(pg.get_by_text("The trade-off we report")).to_be_visible(timeout=60000)
            glide(600, 300, 600)
            pg.wait_for_timeout(2500)
            scroll(500, 50)
            pg.wait_for_timeout(1500)
            to(pg.get_by_text("The trade-off we report"), 900)

        # 10 Audit.
        with Scene("audit") as s:
            nav("/app/audit")
            pg.wait_for_timeout(2500)
            scroll(350, 40)

        # 11 Close on the homepage.
        pg.goto(BASE + "/")
        with Scene("close") as s:
            pg.wait_for_timeout(1000)
        pg.wait_for_timeout(1500)
        timeline["end"] = now()
        video = pg.video
        ctx.close()
        shutil.copy(video.path(), HERE / "raw.webm")
        b.close()
    (HERE / "timeline.json").write_text(json.dumps(timeline, indent=1))
    print("cuts", timeline["cuts"])
    print("page errors:", errors or "none")


if __name__ == "__main__":
    main()
