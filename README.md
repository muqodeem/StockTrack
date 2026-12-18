# StockTrack

**An AI stock agent for health facilities: it watches every shelf in the network, sees shortages and expiries coming, and drafts the fix for a human to approve.**

*Zura Hack, Beta Edition 2026. Tracks: AI & agents, Social impact.*

**Demo video (2:20):** [docs/demo/stocktrack-demo.mp4](docs/demo/stocktrack-demo.mp4), recorded from the real app, narrated with ElevenLabs (voice: Brian). Rebuild it with `scripts/demo_video/` (voice, record, compose).

**Live demo:** https://stocktrack-xzgh.onrender.com (kept awake by a self-ping and a GitHub Actions cron; the demo data resets on each deploy)

![What to do now](docs/screenshots/01-overview.png)

> **Prior work.** StockTrack follows up on our earlier concept, StockBridge (10Alytics Global Hackathon 2026), which matched medicine surpluses to shortages between facilities. All code in this repository is new and was written during Zura Hack (7–20 Dec 2026). The new part is the agent: StockBridge was a dashboard that people had to check. StockTrack works on its own and comes to them.

## Problem

Medicine shortages and medicine waste happen at the same time in the same city. One clinic runs out of oxytocin while another, a few kilometres away, throws out an expired batch. Every facility plans on its own, and the only coordination is unverified "who has X?" messages in WhatsApp groups.

## Plan (build log)

- [x] Stock ledger: append-only, double-entry, conserved across the network
- [x] Forecasting: days of stock, first-expiry-first-out expiry risk, data freshness
- [x] Agent loop: scan → detect → plan (transfer / escalate) → draft → human approves
- [x] Agent tools with hard safety checks (licence, cold chain, controlled medicines, donor reserve)
- [x] Chat channel: staff talk to the agent in English or Pidgin, by text, voice note or bin-card photo
- [x] Transfer lifecycle: requested → reserved → dispatched (cold box checked) → completed, or rejected / cancelled / disputed
- [x] Direct inventory entry (receive, issue, write-off, count, unmet) and reversals
- [x] Offline sync: queued actions replay exactly once; conflicts are reported, not applied
- [x] 90-day impact replay across 10 simulated worlds
- [x] Web app: homepage, agent inbox with map, match drawer, chat (text, photo, voice), store, transfers, impact, audit, role switcher, offline mode, mobile layout
- [x] Proactive agent: checks the network every 15 minutes and after every stock change, then messages the people who can act, once per change
- [x] Tests (37) and a browser script that drives the whole demo
- [x] Docker image, deployed on Render
- [ ] Data export and analysis notebook
- [ ] Evidence brief, pitch deck, demo video

## The agent speaks first

Nobody has to open a dashboard. StockTrack checks every shelf every 15 minutes (`AGENT_INTERVAL_MIN`) and straight after any stock changes, then writes to the people who can act, in their own chat:

- **The store running short:** "Oxytocin will run out in about 3.8 days at your current use, and your next delivery is 8 days away. I've asked Maryland Specialist Hospital for 49 amps (25 would otherwise expire there)."
- **The store that can help:** the request, with **Approve and reserve** / **Not now** in the message itself.
- **A store whose old count blocks a donation:** "Please count your oxytocin… the last count was 25 days ago, so I can't offer any of it to Ikorodu."
- **A store with stock about to expire:** the value at risk, and a promise to offer it to the next store that runs short.
- **Transfers:** approved, on the road, arrived (with a thank-you to the donor for the units rescued), short, declined, and a nudge when one stalls.

Each fact is said once, and again only if it gets more urgent. Stock already on its way counts against a shortage, so the agent never asks twice for the same gap. It never moves stock itself: a pharmacist approves every transfer.

| The donor is asked | The short store hears back |
|---|---|
| ![](docs/screenshots/13-donor-asked.png) | ![](docs/screenshots/14-recipient-updated.png) |

## Talking to the agent

Staff write the way they already write in WhatsApp groups. The agent can look things up on its own, but anything that changes stock becomes a **draft** that a person confirms.

> **Storekeeper:** Gave labour ward 20 oxy amp this morning. OPD ask for malaria test kit 10 but we no get.
> **StockTrack:** I've drafted both: 20 oxy amps issued to Labour Ward, and the 10 malaria test kits for OPD marked as unmet. Tap confirm when ready. Want me to check who nearby can spare the test kits?
>
> **Storekeeper:** how far, who get oxytocin wey fit help us?
> **StockTrack:** Maryland Specialist can spare 20 amps and dey only 72 min away, plus some of dem go expire if dem no use am. Mushin, Agege and Ikeja PHC also fit help. You want me draft request for 20 from Maryland?

A **photo of a paper bin card** is read line by line. Every running balance is recomputed, and lines that don't add up are flagged before anything is drafted. A **voice note** is transcribed and then handled like text.

| Tool | What it does | Changes stock? |
|---|---|---|
| `check_stock` | days left, expiry risk, next delivery for this facility | no |
| `find_stock` | who nearby can safely spare an item, and why others can't | no |
| `my_alerts` | pending proposals and open transfers | no |
| `draft_issue`, `draft_unmet`, `draft_receive`, `draft_count`, `draft_request` | prepare an entry | only after a person confirms |

**Models:** every configured key joins a fallback chain, so a rate limit or a busy model moves the call to the next one instead of failing. Chat: Claude Haiku 5.5 (OpenRouter) → Qwen 3.8 27B (Groq, about 2 s) → Gemini 2.5 Flash → GPT-OSS 120B. Bin-card photos: Claude Haiku 5.5 → Gemini 2.5 Flash → Qwen 3.8. Voice notes: Whisper on Groq. With no key, a deterministic rule parser handles common messages, so the demo never breaks.

## Run it

```bash
cd backend
python -m venv .venv && .venv/Scripts/activate      # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example ../.env                           # add GROQ_API_KEY or OPENROUTER_API_KEY
uvicorn stocktrack.main:app --reload                 # seeds the simulated network on first start
pytest -q                                            # 31 tests

# web app (Node 20+), in another terminal
cd frontend && npm install && npm run dev            # http://localhost:5173, proxies /api to :8000
```

For one server, run `npm run build` in `frontend/`; FastAPI then serves the app at http://localhost:8000.

**Docker:** `docker build -t stocktrack . && docker run -p 8000:8000 -e GROQ_API_KEY=... stocktrack`

**Render:** `render services create --name stocktrack --type web_service --repo https://github.com/Mozzicato/StockTrack --runtime docker --plan free --health-check-path /api/status --env-var GROQ_API_KEY=... --env-var RESET_TOKEN=...` (or use `render.yaml` as a Blueprint). Pushes to `main` redeploy automatically.

**Demo walkthrough in a real browser:** with the server running, `pip install -r backend/requirements-dev.txt && python -m playwright install chromium && python scripts/e2e_screens.py`. It resets the data, plays the whole story below and saves the screenshots in `docs/screenshots`.

## Demo story

1. **What to do now**, as Bisi (storekeeper, Ikorodu). Ikorodu has 3.8 days of oxytocin and the delivery is 8 days away. The agent's docket: move 49 amps from Maryland Specialist, 25 of which would otherwise expire. **Why not the other 5?** lists each reason: no cold storage, lapsed licence, a count 25 days old, too far for a cold-chain run.
2. **Talk to StockTrack.** "Gave labour ward 20 oxy amp this morning. OPD ask for malaria test kit 10 but we no get." becomes two drafts. "Who get oxytocin wey fit help us?" gets an answer in Pidgin. The **sample bin card** photo is read line by line and the line where the card's arithmetic is wrong is flagged.
3. Switch to **Kemi (pharmacist, Maryland)** and approve: the stock is reserved at once.
4. Switch to **Musa (rider)**: dispatch is blocked until the cold box is confirmed.
5. Back to Bisi, **go offline**, confirm the receipt, reconnect: it syncs exactly once and the transfer completes.
6. **Impact** shows the 90-day replay; **Audit** proves every entry balances.

| Docket and map | Ruled-out reasons | Chat in Pidgin | Bin card check |
|---|---|---|---|
| ![](docs/screenshots/01-overview.png) | ![](docs/screenshots/02-match.png) | ![](docs/screenshots/03-chat.png) | ![](docs/screenshots/04-bincard.png) |
| **Cold box before dispatch** | **Offline receipt** | **Impact** | **On a phone** |
| ![](docs/screenshots/06-coldbox.png) | ![](docs/screenshots/07-offline.png) | ![](docs/screenshots/10-impact.png) | ![](docs/screenshots/12-mobile.png) |


All facilities are fictional and all data is simulated.
