import { useMemo, useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { naira } from "../api";
import { useData } from "../session";
import { Verdict } from "../components/ui";

// Baseline is context (grey); StockTrack is the one series in colour. Validated: ΔE 19+ under CVD.
const BASE = "#6f8082";
const AGENT = "#0a6b4b";

interface Metric {
  metric: string; label: string; baseline_mean: number; stocktrack_mean: number;
  change_pct_mean: number; change_pct_min: number; change_pct_max: number; saved_mean: number;
}
interface Impact {
  days: number; worlds: number; facilities: number; summary: Metric[];
  activity: { transfers: number; units_moved: number; units_rescued: number; trips: number; km: number };
  worlds_detail: { world: number; baseline: any; stocktrack: any }[];
  assumptions: Record<string, number>;
}

const fmt = (m: string, v: number) =>
  m.includes("value") || m.includes("spend") ? naira(v) : m.includes("kg") ? `${v.toLocaleString(undefined, { maximumFractionDigits: 1 })} kg` : Math.round(v).toLocaleString();

export default function Impact() {
  const { data, error } = useData<Impact>("/api/impact");
  const [world, setWorld] = useState(1);
  const [view, setView] = useState<"chart" | "table">("chart");

  const daily = useMemo(() => {
    const w = data?.worlds_detail[world - 1];
    if (!w) return [];
    // 7-day rolling sum so the shape reads through day-to-day noise.
    const roll = (a: number[], i: number) => a.slice(Math.max(0, i - 6), i + 1).reduce((x, y) => x + y, 0);
    return w.baseline.daily_unmet.map((_: number, i: number) => ({
      day: i + 1, alone: roll(w.baseline.daily_unmet, i), agent: roll(w.stocktrack.daily_unmet, i),
    }));
  }, [data, world]);

  const perWorld = useMemo(() => data?.worlds_detail.map((w) => ({
    world: `World ${w.world}`, alone: w.baseline.stockout_days, agent: w.stocktrack.stockout_days,
  })) ?? [], [data]);

  if (error) return <p className="error">{error}</p>;
  if (!data) return <Verdict tone="plain" title="Replaying 90 days of the network…" detail="Ten simulated worlds, each run twice. This takes a few seconds the first time." />;

  const by = Object.fromEntries(data.summary.map((m) => [m.metric, m]));
  const pct = (m: Metric) => `${m.change_pct_mean > 0 ? "+" : ""}${Math.round(m.change_pct_mean)}%`;

  return (
    <>
      <Verdict tone="calm"
        title={`With StockTrack, stockouts fell by ${Math.abs(Math.round(by.stockout_days.change_pct_mean))}% and expired stock by ${Math.abs(Math.round(by.expired_value.change_pct_mean))}%`}
        detail={<>The same {data.facilities} stores replayed for {data.days} days, first each planning alone, then with StockTrack. Simulated data, averaged over {data.worlds} worlds.</>}
        how={<>Both runs share the same demand, supplier delays, partial fills and short-dated deliveries. With StockTrack, the agent runs a courier loop every three days and moves only what donors can safely spare. The ranges below show the worst and best of the {data.worlds} worlds.</>}
        actions={
          <div className="seg" role="group" aria-label="View">
            <button aria-pressed={view === "chart"} onClick={() => setView("chart")}>Charts</button>
            <button aria-pressed={view === "table"} onClick={() => setView("table")}>Table</button>
          </div>
        }
      />

      <div className="panel" style={{ marginBottom: 20 }}>
        <div className="figures" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", borderTop: 0 }}>
          {["stockout_days", "unmet_units", "expired_value", "emergency_spend"].map((k) => (
            <div className="figure" key={k} style={{ borderRight: "1px solid var(--rule-2)" }}>
              <b>{pct(by[k])}</b>
              <span>{by[k].label.replace(/ \(.*\)/, "").toLowerCase()}; range {Math.round(by[k].change_pct_min)}% to {Math.round(by[k].change_pct_max)}%</span>
            </div>
          ))}
        </div>
      </div>

      {view === "table" ? (
        <div className="panel table-wrap">
          <table>
            <thead><tr><th>Per quarter, mean of {data.worlds} worlds</th><th className="r">Planning alone</th><th className="r">With StockTrack</th><th className="r">Change</th><th className="r">Range</th></tr></thead>
            <tbody>
              {data.summary.map((m) => (
                <tr key={m.metric}>
                  <td>{m.label}</td>
                  <td className="r">{fmt(m.metric, m.baseline_mean)}</td>
                  <td className="r">{fmt(m.metric, m.stocktrack_mean)}</td>
                  <td className="r" style={{ color: m.change_pct_mean > 0 ? "var(--red)" : undefined, fontWeight: 600 }}>{pct(m)}</td>
                  <td className="r faint">{Math.round(m.change_pct_min)}% to {Math.round(m.change_pct_max)}%</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="grid-overview" style={{ gridTemplateColumns: "1fr 1fr" }}>
          <section className="panel">
            <div className="panel-head">
              <h3>Patient demand left unmet, rolling 7 days</h3>
              <select value={world} onChange={(e) => setWorld(+e.target.value)} aria-label="World" style={{ width: "auto" }}>
                {data.worlds_detail.map((w) => <option key={w.world} value={w.world}>World {w.world}</option>)}
              </select>
            </div>
            <div style={{ height: 280, padding: "12px 8px 4px 0" }}>
              <ResponsiveContainer>
                <LineChart data={daily} margin={{ left: 0, right: 16, top: 8 }}>
                  <CartesianGrid stroke="#e7ecea" vertical={false} />
                  <XAxis dataKey="day" tick={{ fontSize: 12, fill: "#4a5d60" }} tickLine={false} axisLine={{ stroke: "#d6dfdc" }} ticks={[1, 30, 60, 90]} label={{ value: "Day", position: "insideBottomRight", offset: -2, fontSize: 12, fill: "#7b8b8d" }} />
                  <YAxis tick={{ fontSize: 12, fill: "#4a5d60" }} tickLine={false} axisLine={false} width={44} />
                  <Tooltip formatter={(v: number, n: string) => [`${v} units`, n]} labelFormatter={(d) => `Day ${d}`} />
                  <Legend iconType="plainline" wrapperStyle={{ fontSize: 13 }} />
                  <Line type="monotone" dataKey="alone" name="Planning alone" stroke={BASE} strokeWidth={2} dot={false} activeDot={{ r: 4 }} />
                  <Line type="monotone" dataKey="agent" name="With StockTrack" stroke={AGENT} strokeWidth={2} dot={false} activeDot={{ r: 4 }} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </section>
          <section className="panel">
            <div className="panel-head"><h3>Stockout days in each world</h3><span className="faint small">facility-item-days per quarter</span></div>
            <div style={{ height: 280, padding: "12px 8px 4px 0" }}>
              <ResponsiveContainer>
                <BarChart data={perWorld} margin={{ left: 0, right: 16, top: 8 }} barGap={2}>
                  <CartesianGrid stroke="#e7ecea" vertical={false} />
                  <XAxis dataKey="world" tick={{ fontSize: 11, fill: "#4a5d60" }} tickLine={false} axisLine={{ stroke: "#d6dfdc" }} tickFormatter={(w) => w.replace("World ", "")} />
                  <YAxis tick={{ fontSize: 12, fill: "#4a5d60" }} tickLine={false} axisLine={false} width={44} />
                  <Tooltip cursor={{ fill: "#f3f6f5" }} />
                  <Legend iconType="square" wrapperStyle={{ fontSize: 13 }} />
                  <Bar dataKey="alone" name="Planning alone" fill={BASE} radius={[4, 4, 0, 0]} maxBarSize={14} />
                  <Bar dataKey="agent" name="With StockTrack" fill={AGENT} radius={[4, 4, 0, 0]} maxBarSize={14} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </section>
        </div>
      )}

      <div className="grid-overview" style={{ marginTop: 20, gridTemplateColumns: "1fr 1fr" }}>
        <section className="panel panel-pad stack">
          <h3>What the agent did each quarter</h3>
          <p className="muted">
            {Math.round(data.activity.transfers)} transfers moved {Math.round(data.activity.units_moved).toLocaleString()} units on {Math.round(data.activity.trips)} courier loops ({Math.round(data.activity.km).toLocaleString()} km).
            Emergency purchases fell from {Math.round(by.emergency_buys.baseline_mean)} to {Math.round(by.emergency_buys.stocktrack_mean)}, saving about {naira(by.emergency_spend.saved_mean)}.
          </p>
        </section>
        <section className="panel panel-pad stack" style={{ borderColor: "#ecd3a4", background: "var(--amber-2)" }}>
          <h3>The trade-off we report</h3>
          <p style={{ color: "#5e4310" }}>
            Transport and waste emissions go up {pct(by.co2e_kg)} ({fmt("kg", by.co2e_kg.baseline_mean)} to {fmt("kg", by.co2e_kg.stocktrack_mean)} CO₂e). Medicines are light, so the waste avoided carries little carbon, while courier loops add kilometres. Next: ride on distributor vehicles that already make the trip. Emissions from making replacement medicines aren't counted, which favours planning alone.
          </p>
        </section>
      </div>
      <p className="small faint" style={{ marginTop: 16 }}>
        Assumptions: emergency buys cost {data.assumptions.emergency_markup}× and need their own 30 km delivery run; donors always keep {data.assumptions.donor_keep_days} days of their own use;
        {" "}{Math.round(data.assumptions.short_dated_share * 100)}% of deliveries arrive short-dated; incineration {data.assumptions.waste_kg_co2e} kg CO₂e per kg; courier {data.assumptions.trip_kg_co2e_per_km} kg CO₂e per km. All illustrative.
      </p>
    </>
  );
}
