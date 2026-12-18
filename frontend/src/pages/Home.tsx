import { Link } from "react-router-dom";
import { useData } from "../session";
import { Mark } from "../components/ui";

interface Summary { metric: string; change_pct_mean: number; saved_mean: number }

export default function Home() {
  const { data } = useData<{ summary: Summary[] }>("/api/impact");
  const by = Object.fromEntries((data?.summary ?? []).map((m) => [m.metric, m]));
  const pct = (k: string) => (by[k] ? `${Math.abs(Math.round(by[k].change_pct_mean))}%` : "…");
  return (
    <div className="home">
      <header className="home-nav">
        <Link to="/" className="brand"><span className="brand-mark"><Mark /></span><span className="brand-name">StockTrack</span></Link>
        <Link to="/app" className="btn">Open the demo</Link>
      </header>

      <section className="hero">
        <div>
          <h1>One clinic runs out of oxytocin while another, twenty minutes away, watches its batch expire.</h1>
          <p className="lede">
            StockTrack is a stock agent for health facilities. It watches every shelf in the network, sees shortages and expiries coming, and drafts the transfer for a pharmacist to approve. Staff keep using WhatsApp-style messages, voice notes and the paper bin cards they already have.
          </p>
          <div className="row">
            <Link to="/app" className="btn primary">Open the demo</Link>
            <Link to="/app/chat" className="btn">Talk to the agent</Link>
          </div>
        </div>
        <div className="phone reveal" aria-label="An example conversation">
          <div className="phone-head"><span>Ikorodu General Hospital store</span><span>StockTrack</span></div>
          <div className="bubble user">Gave labour ward 20 oxy amp this morning. OPD ask for malaria test kit 10 but we no get.</div>
          <div className="bubble agent">
            Drafted both for you to confirm.
            <div className="draft"><b>Issue 20 amps of oxytocin to Labour ward</b></div>
            <div className="draft"><b>Unmet request: 10 malaria tests for OPD</b></div>
          </div>
          <div className="bubble user">Who get oxytocin wey fit help us?</div>
          <div className="bubble agent">Maryland Specialist fit spare 49 amps, 72 min away. 25 of dem go expire if dem no use am. Make I draft the request?</div>
        </div>
      </section>

      <section className="band">
        <h2>It works the way a good pharmacist would, all day, for every store at once.</h2>
        <div className="loop">
          <div><b>Watches</b><p>Every issue, receipt and count lands in a ledger where stock can't appear or vanish. Requests you couldn't supply count as demand.</p></div>
          <div><b>Forecasts</b><p>Days left before the next delivery, what will expire unused, and how far to trust each figure since its last count.</p></div>
          <div><b>Drafts the fix</b><p>Finds who can spare it safely: valid licence, cold chain at both ends, three weeks kept for their own patients, never a controlled medicine.</p></div>
          <div><b>Waits for a yes</b><p>A pharmacist approves, the stock is reserved, a rider carries it in a cold box, and the receiving store confirms what arrived.</p></div>
        </div>
      </section>

      <section className="band" style={{ background: "var(--paper)" }}>
        <h2>In a 90-day replay of 11 facilities, across 10 simulated worlds</h2>
        <div className="facts">
          <div><b>{pct("stockout_days")} fewer</b><p>days that a facility had none of something its patients needed.</p></div>
          <div><b>{pct("expired_value")} less</b><p>medicine value lost to expiry, because stock about to expire goes where it gets used.</p></div>
          <div><b>{by.emergency_spend ? `₦${(by.emergency_spend.saved_mean / 1e6).toFixed(1)}M` : "…"} saved</b><p>per quarter on emergency purchases that a nearby store could have covered.</p></div>
        </div>
        <p className="muted" style={{ marginTop: 24, maxWidth: "70ch" }}>
          The trade-off: courier loops raise transport and waste emissions by {pct("co2e_kg")}. We report it rather than hide it. All facilities are fictional and all data is simulated.
        </p>
      </section>

      <footer className="home-foot">
        <span>StockTrack, built for Zura Hack 2026. Follows our earlier StockBridge concept.</span>
        <span>Recommends only. Licensed pharmacists approve every transfer.</span>
      </footer>
    </div>
  );
}
