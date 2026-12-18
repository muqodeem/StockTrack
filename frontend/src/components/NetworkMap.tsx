import { useEffect, useRef } from "react";
import L from "leaflet";

export interface MapFacility {
  id: string;
  name: string;
  kind: string;
  lat: number;
  lon: number;
  cold_chain: boolean;
  licence_ok: boolean;
  days_since_count: number;
  short: string[];
  expiring_value: number;
}

const COLOR = { red: "#c23a2b", amber: "#b7791f", green: "#0a6b4b", grey: "#7b8b8d" };

export function facilityTone(f: MapFacility): keyof typeof COLOR {
  if (!f.licence_ok) return "grey";
  if (f.short.length) return "red";
  if (f.expiring_value > 0) return "amber";
  return "green";
}

export default function NetworkMap({ facilities, onPick }: { facilities: MapFacility[]; onPick?: (id: string) => void }) {
  const el = useRef<HTMLDivElement>(null);
  const map = useRef<L.Map | null>(null);
  const layer = useRef<L.LayerGroup | null>(null);

  useEffect(() => {
    if (!el.current || map.current) return;
    map.current = L.map(el.current, { scrollWheelZoom: false, zoomControl: true, attributionControl: true });
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      maxZoom: 18,
      className: "muted-tiles",
    }).addTo(map.current);
    layer.current = L.layerGroup().addTo(map.current);
    return () => {
      map.current?.remove();
      map.current = null;
    };
  }, []);

  useEffect(() => {
    if (!map.current || !layer.current || !facilities.length) return;
    layer.current.clearLayers();
    const bounds: L.LatLngExpression[] = [];
    for (const f of facilities) {
      const tone = facilityTone(f);
      const size = f.kind === "public_hospital" ? 11 : f.kind === "phc" ? 7 : 9;
      const m = L.circleMarker([f.lat, f.lon], {
        radius: size, color: "#fff", weight: 2, fillColor: COLOR[tone], fillOpacity: 0.95,
      }).addTo(layer.current);
      const lines = [
        `<b>${f.name}</b>`,
        f.short.length ? `Short of ${f.short.join(", ")}` : "No shortages",
        f.licence_ok ? "" : "Pharmacy licence lapsed",
        f.cold_chain ? "" : "No cold storage",
        f.days_since_count > 7 ? `Last counted ${f.days_since_count} days ago` : "",
      ].filter(Boolean);
      m.bindTooltip(lines.join("<br>"), { direction: "top", offset: [0, -6] });
      if (onPick) m.on("click", () => onPick(f.id));
      bounds.push([f.lat, f.lon]);
    }
    map.current.fitBounds(L.latLngBounds(bounds), { padding: [24, 24] });
  }, [facilities, onPick]);

  return <div ref={el} className="map" role="img" aria-label="Map of facilities in the network, coloured by stock status" />;
}
