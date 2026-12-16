# StockTrack

**An AI stock agent for health facilities: it watches every shelf in the network, sees shortages and expiries coming, and drafts the fix for a human to approve.**

*Zura Hack · Beta Edition 2026 · Tracks: AI & agents, Social impact*

> **Prior work.** StockTrack follows up on our earlier concept, StockBridge (10Alytics Global Hackathon 2026), which matched medicine surpluses to shortages between facilities. All code in this repository is new and was written during Zura Hack (7–20 Dec 2026). The new part is the agent: StockBridge was a dashboard that people had to check. StockTrack works on its own and comes to them.

## Problem

Medicine shortages and medicine waste happen at the same time in the same city. One clinic runs out of oxytocin while another, a few kilometres away, throws out an expired batch. Every facility plans on its own, and the only coordination is unverified "who has X?" messages in WhatsApp groups.

## Plan (build log)

- [ ] Stock ledger: append-only, double-entry, conserved across the network
- [ ] Forecasting: days of stock, first-expiry-first-out expiry risk, data freshness
- [ ] Agent loop: scan → detect → plan (transfer / escalate) → draft → human approves
- [ ] Agent tools with hard safety checks (licence, cold chain, controlled medicines, donor reserve)
- [ ] Chat channel: staff talk to the agent in English or Pidgin, by text or bin-card photo
- [ ] Transfer lifecycle with reservations
- [ ] Web app: agent inbox, network view, chat, audit trail
- [ ] Tests, simulated impact, demo video
