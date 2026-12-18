# StockTrack

**An AI stock agent for health facilities: it watches every shelf in the network, sees shortages and expiries coming, and drafts the fix for a human to approve.**

*Zura Hack · Beta Edition 2026 · Tracks: AI & agents, Social impact*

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
- [ ] Web app: agent inbox, network view, chat, audit trail
- [x] Tests (30)
- [ ] Data export and analysis notebook
- [ ] Deploy, screenshots, evidence brief, pitch deck, demo video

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

**Models:** Claude Haiku 5.5 via OpenRouter if `OPENROUTER_API_KEY` is set; otherwise Qwen 3.8 27B on Groq (text, tools and photos), with GPT-OSS 120B as a fallback and Whisper for voice. With no key, a deterministic rule parser handles common messages, so the demo never breaks.

## Run it

```bash
cd backend
python -m venv .venv && .venv/Scripts/activate      # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example ../.env                           # add GROQ_API_KEY or OPENROUTER_API_KEY
uvicorn stocktrack.main:app --reload                 # seeds the simulated network on first start
pytest -q                                            # 30 tests
```

All facilities are fictional and all data is simulated.
