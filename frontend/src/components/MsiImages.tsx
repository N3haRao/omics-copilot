import { useEffect, useMemo, useRef, useState } from "react";
import type { MsiImages } from "../api";

// Ion images and region maps of every section, drawn pixel by pixel on canvases. The server sends each section as a
// small image of 8-bit codes (255 = no pixel): for an ion image 0..254 is the intensity from 0 to the lipid's 99.5th
// percentile, for a map it is the region number. Hover a pixel for its value or region.

const VIRIDIS = ["#440154", "#482878", "#3e4989", "#31688e", "#26828e", "#1f9e89", "#35b779", "#6ece58", "#b5de2b", "#fde725"];
export const CATEGORY_COLORS = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf",
  "#aec7e8", "#ffbb78", "#98df8a", "#ff9896", "#c5b0d5", "#c49c94"];

function hex(c: string): [number, number, number] {
  return [parseInt(c.slice(1, 3), 16), parseInt(c.slice(3, 5), 16), parseInt(c.slice(5, 7), 16)];
}

function viridisLut(): Uint8ClampedArray {
  const lut = new Uint8ClampedArray(256 * 3);
  const stops = VIRIDIS.map(hex);
  for (let i = 0; i < 255; i++) {
    const t = (i / 254) * (stops.length - 1);
    const a = Math.floor(t), b = Math.min(stops.length - 1, a + 1), f = t - a;
    for (let k = 0; k < 3; k++) lut[i * 3 + k] = stops[a][k] + (stops[b][k] - stops[a][k]) * f;
  }
  return lut;
}

function categoryLut(n: number): Uint8ClampedArray {
  const lut = new Uint8ClampedArray(256 * 3);
  for (let i = 0; i < 255; i++) {
    const c = i < n ? hex(CATEGORY_COLORS[i % CATEGORY_COLORS.length]) : [225, 225, 225];
    lut.set(c, i * 3);
  }
  return lut;
}

function decode(b64: string): Uint8Array {
  const s = atob(b64);
  const out = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
  return out;
}

type Props = {
  images: MsiImages;
  kind: "intensity" | "category";
  categories?: string[];
  max?: number | null;                 // intensity at code 254 (a.u.)
  groupColors?: Record<string, string>;
  background?: string;
  cellPx?: number;                     // largest section drawn about this wide
};

export default function MsiImageGrid({ images, kind, categories = [], max, groupColors = {}, background, cellPx = 190 }: Props) {
  const lut = useMemo(() => (kind === "intensity" ? viridisLut() : categoryLut(categories.length)), [kind, categories.length]);
  const decoded = useMemo(() => images.sections.map((s) => ({ ...s, bytes: decode(s.data) })), [images]);
  const maxW = Math.max(1, ...decoded.map((s) => s.width));
  const scale = Math.max(1, cellPx / maxW);
  const [tip, setTip] = useState<{ x: number; y: number; text: string } | null>(null);
  const bg = background ?? (kind === "intensity" ? "#000000" : "#ffffff");
  return (
    <div className="msi-grid-wrap">
      <div className="msi-grid">
        {decoded.map((s) => (
          <figure key={s.name} className="msi-cell">
            <figcaption style={{ color: groupColors[s.group ?? ""] ?? undefined }} title={s.group ? `${s.name} (${s.group})` : s.name}>
              {s.name}{s.group ? <span className="muted"> · {s.group}</span> : null}
            </figcaption>
            <SectionCanvas s={s} lut={lut} scale={scale} bg={bg}
              onHover={(code, ev) => {
                if (code === null) { setTip(null); return; }
                const text = code === 255 ? "" : kind === "intensity"
                  ? `${s.name}: ${max ? ((code / 254) * max).toPrecision(3) : code} a.u.`
                  : `${s.name}: ${categories[code] ?? "outside the listed regions"}`;
                setTip(text ? { x: ev.clientX, y: ev.clientY, text } : null);
              }} />
          </figure>
        ))}
      </div>
      {kind === "intensity" && (
        <div className="msi-colorbar" aria-label="Colour scale">
          <span className="small muted">0</span>
          <span className="bar" style={{ background: `linear-gradient(to right, ${VIRIDIS.join(",")})` }} />
          <span className="small muted">{max ? `${Number(max).toPrecision(3)} a.u.` : "max"}</span>
        </div>
      )}
      {kind === "category" && categories.length > 0 && (
        <div className="msi-legend">
          {categories.map((c, i) => (
            <span key={c}><i style={{ background: CATEGORY_COLORS[i % CATEGORY_COLORS.length] }} />{c}</span>
          ))}
        </div>
      )}
      {tip && <div className="msi-tip" style={{ left: tip.x + 12, top: tip.y + 12 }}>{tip.text}</div>}
    </div>
  );
}

function SectionCanvas({ s, lut, scale, bg, onHover }: {
  s: { width: number; height: number; bytes: Uint8Array }; lut: Uint8ClampedArray; scale: number; bg: string;
  onHover: (code: number | null, ev: React.MouseEvent) => void;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    c.width = s.width; c.height = s.height;
    const ctx = c.getContext("2d");
    if (!ctx) return;
    const img = ctx.createImageData(s.width, s.height);
    const [br, bgc, bb] = hex(bg.length === 7 ? bg : "#000000");
    for (let i = 0; i < s.bytes.length; i++) {
      const v = s.bytes[i];
      const o = i * 4;
      if (v === 255) { img.data[o] = br; img.data[o + 1] = bgc; img.data[o + 2] = bb; img.data[o + 3] = 255; continue; }
      img.data[o] = lut[v * 3]; img.data[o + 1] = lut[v * 3 + 1]; img.data[o + 2] = lut[v * 3 + 2]; img.data[o + 3] = 255;
    }
    ctx.putImageData(img, 0, 0);
  }, [s, lut, bg]);
  return (
    <canvas ref={ref} className="msi-canvas" style={{ width: s.width * scale, height: s.height * scale }}
      onMouseLeave={(e) => onHover(null, e)}
      onMouseMove={(e) => {
        const r = (e.target as HTMLCanvasElement).getBoundingClientRect();
        const x = Math.floor(((e.clientX - r.left) / r.width) * s.width);
        const y = Math.floor(((e.clientY - r.top) / r.height) * s.height);
        if (x < 0 || y < 0 || x >= s.width || y >= s.height) { onHover(null, e); return; }
        onHover(s.bytes[y * s.width + x], e);
      }} />
  );
}
