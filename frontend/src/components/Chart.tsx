import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import Scatter, { groupColor, themeColour } from "./Scatter";
import { UmapPlot } from "./InteractivePlots";
import type { UmapPoints } from "../api";

// Interactive charts drawn from a small description the server builds from the code bank's result tables
// (see backend/app/figspecs.py): bar, heatmap, box, line, dot and scatter. Hover shows the numbers behind each mark,
// legend entries hide a series, and "Save view (PNG)" saves what is on screen.

export type BarSpec = {
  type: "bar"; orientation?: "v" | "h"; categories: string[]; stacked?: boolean;
  series: { name: string; color?: string; values: (number | null)[] }[];
  tooltips?: string[][]; refLines?: number[]; categoryColors?: string[];
  categoryGroups?: string[] | null;         // colour bars by group (one series)
  legendItems?: { name: string; color: string }[];
  compact?: boolean;                         // many narrow bars (histogram): fewer axis labels
};
export type HeatmapSpec = {
  type: "heatmap"; rows: string[]; cols: string[]; values: (number | null)[][]; scale: "diverging" | "sequential";
  zLabel: string; zMin?: number; zMax?: number; cellText?: boolean;
  colAnnotations?: { name: string; values: string[] }[]; rowAnnotations?: { name: string; values: string[] }[];
  rowTooltips?: string[][]; valueText?: (string | null)[][];
  reverse?: boolean;                         // sequential scale, small values dark (distances)
  compactAxes?: boolean;                     // many rows/columns: label only some
};
export type BoxSpec = {
  type: "box"; categories: string[]; stats: ({ min: number; q1: number; median: number; q3: number; max: number; n?: number } | null)[];
  colorGroups?: string[]; points?: { category: number; y: number; label?: string }[]; refLines?: number[];
  notes?: string[];                          // a line per box in its tooltip
};
export type LineSpec = {
  type: "line"; series: { name: string; group?: string; x: number[]; y: number[]; width?: number }[];
  rug?: number[]; rugLabels?: string[]; refLines?: number[];   // tick marks under the curve (GSEA: the set's genes)
  xTicks?: { at: number; label: string }[];                    // named x positions instead of numbers (e.g. TSS, TES)
  shade?: [number, number]; vRefs?: number[]; valueSuffix?: string;   // shaded x band, vertical lines, unit in the tooltip
};
export type DotGridSpec = {
  type: "dotgrid"; rows: string[]; cols: string[]; size: (number | null)[][]; color: (number | null)[][]; text?: string[][];
  sizeLabel: string; colorLabel: string;
};
export type DotSpec = {
  type: "dot"; rows: string[]; x: number[]; size: number[]; color: number[]; sizeLabel: string; colorLabel: string; tooltips?: string[][];
};
export type ScatterSpec = {
  type: "scatter"; x: (number | null)[]; y: (number | null)[]; group: number[]; groups: { name: string; color?: string }[];
  label?: string[]; fields?: { name: string; values: (string | number | null)[] }[]; labelled?: number[];
  hLines?: number[]; vLines?: number[]; diagonal?: boolean; radius?: number; noBackground?: boolean;
  colorValues?: (number | null)[]; colorLabel?: string; equalAspect?: boolean;
};
export type PanelsSpec = { type: "panels"; label: string; panels: { name: string; spec: ChartSpec }[] };
export type UmapSpec = { type: "umap"; colourBy: string };
export type GridSpec = { type: "grid"; items: { name: string; spec: ChartSpec }[] };
export type MessageSpec = { type: "message"; text: string };
export type ChartSpec = (BarSpec | HeatmapSpec | BoxSpec | LineSpec | DotSpec | ScatterSpec | PanelsSpec | UmapSpec | DotGridSpec | GridSpec | MessageSpec) & {
  title?: string; xLabel?: string; yLabel?: string; note?: string; height?: number;
};

const css = (name: string, fb: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fb;
const fmt = (v: number | null | undefined) =>
  v === null || v === undefined || !Number.isFinite(v) ? "–"
    : Math.abs(v) !== 0 && (Math.abs(v) < 1e-3 || Math.abs(v) >= 1e6) ? v.toExponential(2) : v.toLocaleString(undefined, { maximumFractionDigits: 3 });

function ticks(a: number, b: number, n = 5): number[] {
  const span = b - a;
  if (!(span > 0)) return [a];
  const mag = 10 ** Math.floor(Math.log10(span / n));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n) ?? 10 * mag;
  const out: number[] = [];
  for (let v = Math.ceil(a / step) * step; v <= b + step * 1e-9; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : +v.toPrecision(12));
  return out;
}
const tickText = (v: number) => (Math.abs(v) >= 1e5 ? v.toExponential(0) : String(+v.toFixed(3)));

function useWidth() {
  const ref = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(640);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setW(Math.max(280, el.clientWidth)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return { ref, w };
}

function colours() {
  return { text: css("--text", "#1c2430"), muted: css("--muted", "#5b6676"), border: css("--border", "#dde1e7"),
    surface: css("--surface", "#ffffff"), up: css("--up", "#d55e00"), down: css("--down", "#0072b2"), accent: css("--accent", "#1f6feb") };
}

// Theme colours for the scales (styles.css: --heat-up, --heat-down, --heat-low, --heat-high), as RGB
const rgbCache = new Map<string, { t: number; v: number[] }>();
function rgbOf(name: string, fb: number[]): number[] {
  const c = rgbCache.get(name);
  if (c && Date.now() - c.t < 1000) return c.v;
  const h = css(name, "").replace("#", "");
  const v = /^[0-9a-f]{6}$/i.test(h) ? [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)) : fb;
  rgbCache.set(name, { t: Date.now(), v });
  return v;
}

// Colour scales: blue-white-orange (diverging, centred on 0) and white-to-blue (sequential)
function lerp(a: number[], b: number[], t: number) { return a.map((x, i) => Math.round(x + (b[i] - x) * t)); }
const hex = (c: number[]) => `rgb(${c[0]},${c[1]},${c[2]})`;
function scaleColour(v: number | null, lo: number, hi: number, kind: "diverging" | "sequential", dark: boolean, reverse = false) {
  if (v === null || !Number.isFinite(v)) return dark ? "#2a2f37" : "#eeeeee";
  if (reverse) v = hi - (v - lo);
  const mid = dark ? [40, 44, 52] : [247, 247, 247];
  if (kind === "diverging") {
    const m = Math.max(Math.abs(lo), Math.abs(hi)) || 1, t = Math.max(-1, Math.min(1, v / m));
    return hex(t >= 0 ? lerp(mid, rgbOf("--heat-up", [213, 94, 0]), t) : lerp(mid, rgbOf("--heat-down", [0, 114, 178]), -t));
  }
  const t = hi > lo ? Math.max(0, Math.min(1, (v - lo) / (hi - lo))) : 0;
  return hex(lerp(dark ? [30, 36, 46] : rgbOf("--heat-low", [239, 246, 255]), rgbOf("--heat-high", [8, 48, 107]), t));
}

function Tip({ tip }: { tip: { x: number; y: number; body: ReactNode; w: number } | null }) {
  if (!tip) return null;
  return <div className="scatter-tip" style={{ left: Math.min(tip.x + 14, tip.w - 240), top: tip.y + 14 }}>{tip.body}</div>;
}

function savePng(svg: SVGSVGElement | null, name: string) {
  if (!svg) return;
  const xml = new XMLSerializer().serializeToString(svg);
  const img = new Image();
  const scale = 2;
  img.onload = () => {
    const c = document.createElement("canvas");
    c.width = svg.clientWidth * scale; c.height = svg.clientHeight * scale;
    const ctx = c.getContext("2d")!;
    ctx.scale(scale, scale); ctx.drawImage(img, 0, 0);
    const a = document.createElement("a"); a.href = c.toDataURL("image/png"); a.download = `${name}.png`; a.click();
  };
  img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(xml);
}

function Legend({ items, hidden, toggle, extra, before }: {
  items: { name: string; color: string }[]; hidden: Set<number>; toggle: (i: number) => void; extra?: ReactNode;
  before?: { name: string; color: string }[];
}) {
  return (
    <div className="scatter-legend">
      {(before ?? []).map((g) => <span key={g.name} className="legend-item static"><span className="swatch" style={{ background: g.color }} />{g.name}</span>)}
      {items.map((g, i) => (
        <button key={i} type="button" className={`legend-item${hidden.has(i) ? " off" : ""}`} onClick={() => toggle(i)} aria-pressed={!hidden.has(i)}>
          <span className="swatch" style={{ background: g.color }} />{g.name}</button>))}
      <span className="spacer" />
      {extra}
    </div>
  );
}

const lines = (rows: (string | number)[] | undefined) => rows?.map((r, i) => <div key={i}>{String(r)}</div>);

// ---- Bar ---------------------------------------------------------------------------------------------------
function Bar({ s, name }: { s: BarSpec & ChartSpec; name: string }) {
  const { ref, w } = useWidth();
  const svg = useRef<SVGSVGElement>(null);
  const [hidden, setHidden] = useState<Set<number>>(new Set());
  const [tip, setTip] = useState<{ x: number; y: number; body: ReactNode; w: number } | null>(null);
  const [sortBy, setSortBy] = useState<"given" | "value">("given");
  const C = colours();
  const horiz = s.orientation === "h";
  const series = s.series.map((x, i) => ({ ...x, color: themeColour(x.color) ?? (s.series.length === 1 ? C.accent : groupColor(i)) }));
  const catGroups = s.categoryGroups && s.series.length === 1 ? [...new Set(s.categoryGroups)] : [];
  const catColour = (ci: number) => themeColour(s.categoryColors?.[ci]) ?? (catGroups.length ? groupColor(catGroups.indexOf(s.categoryGroups![ci])) : undefined);
  const vis = series.map((_, i) => !hidden.has(i));
  const total = (ci: number) => series.reduce((a, x, i) => a + (vis[i] ? x.values[ci] ?? 0 : 0), 0);
  const order = useMemo(() => {
    const idx = s.categories.map((_, i) => i);
    if (sortBy === "value") idx.sort((a, b) => total(b) - total(a));
    return idx;
  }, [s.categories, sortBy, hidden]); // eslint-disable-line react-hooks/exhaustive-deps

  let lo = 0, hi = 0;
  for (let ci = 0; ci < s.categories.length; ci++) {
    if (s.stacked) {
      let pos = 0, neg = 0;
      series.forEach((x, i) => { if (!vis[i]) return; const v = x.values[ci] ?? 0; if (v >= 0) pos += v; else neg += v; });
      hi = Math.max(hi, pos); lo = Math.min(lo, neg);
    } else series.forEach((x, i) => { if (vis[i]) { const v = x.values[ci] ?? 0; hi = Math.max(hi, v); lo = Math.min(lo, v); } });
  }
  for (const r of s.refLines ?? []) { hi = Math.max(hi, r); lo = Math.min(lo, r); }
  if (hi === lo) hi = lo + 1;
  const pad = (hi - lo) * 0.06; hi += hi > 0 ? pad : 0; lo -= lo < 0 ? pad : 0;

  const longest = Math.max(...s.categories.map((c) => c.length), 4);
  const n = s.categories.length;
  const rotate = !s.compact && (n > 8 || longest > 10);
  const every = s.compact ? Math.ceil(n / 10) : 1;
  const M = horiz ? { l: Math.min(320, 12 + longest * 6.4), r: 16, t: 8, b: 40 } : { l: 58, r: 12, t: 8, b: rotate ? Math.min(150, 20 + longest * 5.6) : 40 };
  const band = horiz ? 22 : Math.max(8, (w - M.l - M.r) / n);
  const height = horiz ? M.t + M.b + n * band : (s.height ?? 340);
  const plotW = w - M.l - M.r, plotH = height - M.t - M.b;
  const val = (v: number) => horiz ? M.l + ((v - lo) / (hi - lo)) * plotW : M.t + plotH - ((v - lo) / (hi - lo)) * plotH;
  const groupsShown = s.stacked ? 1 : series.filter((_, i) => vis[i]).length || 1;
  const bars: ReactNode[] = [];
  order.forEach((ci, pos) => {
    const b0 = (horiz ? M.t : M.l) + pos * (horiz ? band : (plotW / n));
    const bw = (horiz ? band : plotW / n) * 0.78, off = (horiz ? band : plotW / n) * 0.11;
    let pos0 = 0, neg0 = 0, k = 0;
    series.forEach((x, i) => {
      if (!vis[i]) return;
      const v = x.values[ci];
      if (v === null || v === undefined) { k++; return; }
      let a: number, b: number;
      if (s.stacked) { if (v >= 0) { a = pos0; b = pos0 + v; pos0 = b; } else { a = neg0 + v; b = neg0; neg0 = a; } }
      else { a = Math.min(0, v); b = Math.max(0, v); }
      const sub = s.stacked ? bw : bw / groupsShown, start = b0 + off + (s.stacked ? 0 : k * sub);
      const p1 = val(a), p2 = val(b);
      const colour = (series.length === 1 && catColour(ci)) || x.color;
      const body = (<><strong>{s.categories[ci]}</strong>{series.length > 1 && <div>{x.name}: <strong>{fmt(v)}</strong></div>}
        {series.length === 1 && <div><strong>{fmt(v)}</strong></div>}{lines(s.tooltips?.[ci])}</>);
      bars.push(<rect key={`${ci}-${i}`} x={horiz ? Math.min(p1, p2) : start} y={horiz ? start : Math.min(p1, p2)}
        width={horiz ? Math.max(1, Math.abs(p2 - p1)) : Math.max(1, sub - 1)} height={horiz ? Math.max(1, sub - 1) : Math.max(1, Math.abs(p2 - p1))}
        fill={colour} rx={1.5}
        onMouseMove={(e) => { const r = ref.current!.getBoundingClientRect(); setTip({ x: e.clientX - r.left, y: e.clientY - r.top, body, w }); }}
        onMouseLeave={() => setTip(null)} />);
      k++;
    });
  });
  const tk = ticks(lo, hi);
  return (
    <div>
      <Legend items={s.series.length > 1 ? series : []} hidden={hidden}
        before={[...(s.legendItems ?? []).map((g) => ({ ...g, color: themeColour(g.color)! })), ...catGroups.map((g, i) => ({ name: g, color: groupColor(i) }))]} toggle={(i) => { const h = new Set(hidden); if (h.has(i)) h.delete(i); else h.add(i); if (h.size < series.length) setHidden(h); }}
        extra={<>{n > 2 && !s.stacked && <button type="button" className="secondary small-btn" onClick={() => setSortBy(sortBy === "given" ? "value" : "given")}>
          {sortBy === "given" ? "Sort by value" : "Original order"}</button>}
          <button type="button" className="secondary small-btn" onClick={() => savePng(svg.current, name)}>Save view (PNG)</button></>} />
      <div ref={ref} className="chart-wrap">
        <svg ref={svg} width={w} height={height} xmlns="http://www.w3.org/2000/svg" style={{ fontFamily: "system-ui, sans-serif", fontSize: 11 }}>
          <rect width={w} height={height} fill={C.surface} />
          {tk.map((t) => horiz
            ? <g key={t}><line x1={val(t)} x2={val(t)} y1={M.t} y2={M.t + plotH} stroke={C.border} /><text x={val(t)} y={M.t + plotH + 14} textAnchor="middle" fill={C.muted}>{tickText(t)}</text></g>
            : <g key={t}><line x1={M.l} x2={M.l + plotW} y1={val(t)} y2={val(t)} stroke={C.border} /><text x={M.l - 6} y={val(t) + 4} textAnchor="end" fill={C.muted}>{tickText(t)}</text></g>)}
          {bars}
          {(s.refLines ?? []).map((r) => horiz ? <line key={r} x1={val(r)} x2={val(r)} y1={M.t} y2={M.t + plotH} stroke={C.muted} strokeDasharray="4 3" />
            : <line key={r} x1={M.l} x2={M.l + plotW} y1={val(r)} y2={val(r)} stroke={C.muted} strokeDasharray="4 3" />)}
          {horiz ? <line x1={val(0)} x2={val(0)} y1={M.t} y2={M.t + plotH} stroke={C.muted} /> : <line x1={M.l} x2={M.l + plotW} y1={val(0)} y2={val(0)} stroke={C.muted} />}
          {order.map((ci, pos) => (!horiz && pos % every !== 0) ? null : horiz
            ? <text key={ci} x={M.l - 6} y={M.t + pos * band + band / 2 + 4} textAnchor="end" fill={C.text}><title>{s.categories[ci]}</title>{s.categories[ci].length > 52 ? s.categories[ci].slice(0, 50) + "…" : s.categories[ci]}</text>
            : <text key={ci} transform={`translate(${M.l + (pos + (s.compact ? 0 : 0.5)) * (plotW / n)},${M.t + plotH + 12}) rotate(${rotate ? -40 : 0})`}
              textAnchor={rotate ? "end" : "middle"} fill={C.text}>{s.compact ? s.categories[ci].split("–")[0] : s.categories[ci].length > 26 ? s.categories[ci].slice(0, 24) + "…" : s.categories[ci]}</text>)}
          {s.xLabel && (horiz || !rotate) && <text x={M.l + plotW / 2} y={height - 6} textAnchor="middle" fill={C.text} fontSize={12}>{s.xLabel}</text>}
          {s.yLabel && !horiz && <text transform={`translate(14,${M.t + plotH / 2}) rotate(-90)`} textAnchor="middle" fill={C.text} fontSize={12}>{s.yLabel}</text>}
        </svg>
        <Tip tip={tip} />
      </div>
    </div>
  );
}

// ---- Heatmap -----------------------------------------------------------------------------------------------
function Heatmap({ s, name }: { s: HeatmapSpec & ChartSpec; name: string }) {
  const { ref, w } = useWidth();
  const svg = useRef<SVGSVGElement>(null);
  const [tip, setTip] = useState<{ x: number; y: number; body: ReactNode; w: number } | null>(null);
  const C = colours();
  const dark = false;  // one light theme
  let lo = Infinity, hi = -Infinity;
  for (const r of s.values) for (const v of r) if (v !== null && Number.isFinite(v)) { lo = Math.min(lo, v); hi = Math.max(hi, v); }
  if (s.zMin !== undefined) lo = s.zMin; if (s.zMax !== undefined) hi = s.zMax;
  if (!Number.isFinite(lo)) { lo = 0; hi = 1; }
  const annCols = s.colAnnotations ?? [], annRows = s.rowAnnotations ?? [];
  const longRow = Math.max(...s.rows.map((r) => r.length), 3), longCol = Math.max(...s.cols.map((c) => c.length), 3);
  const M = { l: Math.min(260, 10 + longRow * 6.2) + annRows.length * 14, r: 90, t: 8 + annCols.length * 14, b: Math.min(160, 16 + longCol * 5.8) };
  if (s.compactAxes) { M.l = Math.min(200, 10 + longRow * 6.2); M.b = Math.min(130, 16 + longCol * 5.8); }
  const small = s.rows.length <= 8 && s.cols.length <= 8;   // e.g. an overlap table: big cells with the numbers in them
  const cw = s.compactAxes ? Math.max(2, (w - M.l - M.r) / s.cols.length) : Math.max(6, Math.min(small ? 120 : 48, (w - M.l - M.r) / s.cols.length));
  const ch = s.compactAxes ? Math.max(2, Math.min(6, 420 / s.rows.length)) : small ? 40 : Math.max(8, Math.min(26, s.rows.length > 60 ? 9 : 18));
  const gap = s.compactAxes ? 0 : 0.5;
  const rowEvery = s.compactAxes ? Math.ceil(s.rows.length / 8) : 1, colEvery = s.compactAxes ? Math.ceil(s.cols.length / 8) : 1;
  const plotW = cw * s.cols.length, plotH = ch * s.rows.length, height = M.t + plotH + M.b;
  const levelColours = (vals: string[]) => { const lv = [...new Set(vals)]; return (v: string) => groupColor(lv.indexOf(v)); };
  const move = (e: React.MouseEvent, body: ReactNode) => { const r = ref.current!.getBoundingClientRect(); setTip({ x: e.clientX - r.left, y: e.clientY - r.top, body, w }); };
  const legendY = (t: number) => M.t + plotH * (1 - t);
  return (
    <div>
      <div className="scatter-legend"><span className="muted small">{s.zLabel}</span>
        {annCols.map((a) => { const col = levelColours(a.values); return [...new Set(a.values)].map((v) => (
          <span key={a.name + v} className="legend-item"><span className="swatch" style={{ background: col(v) }} />{a.name}: {v}</span>)); })}
        <span className="spacer" />
        <button type="button" className="secondary small-btn" onClick={() => savePng(svg.current, name)}>Save view (PNG)</button></div>
      <div ref={ref} className="chart-wrap" style={{ overflowX: "auto" }}>
        <svg ref={svg} width={Math.max(w, M.l + plotW + M.r)} height={height} xmlns="http://www.w3.org/2000/svg" style={{ fontFamily: "system-ui, sans-serif", fontSize: 11 }}>
          <rect width="100%" height={height} fill={C.surface} />
          {annCols.map((a, k) => { const col = levelColours(a.values); return a.values.map((v, j) => (
            <rect key={`ca${k}-${j}`} x={M.l + j * cw} y={M.t - (annCols.length - k) * 14} width={cw - 0.5} height={12} fill={col(v)}
              onMouseMove={(e) => move(e, <><strong>{s.cols[j]}</strong><div>{a.name}: {v}</div></>)} onMouseLeave={() => setTip(null)} />)); })}
          {annRows.map((a, k) => { const col = levelColours(a.values); return a.values.map((v, i) => (
            <rect key={`ra${k}-${i}`} x={M.l - (annRows.length - k) * 14} y={M.t + i * ch} width={12} height={ch - 0.5} fill={col(v)}
              onMouseMove={(e) => move(e, <><strong>{s.rows[i]}</strong><div>{a.name}: {v}</div></>)} onMouseLeave={() => setTip(null)} />)); })}
          {s.values.map((r, i) => r.map((v, j) => (
            <rect key={`${i}-${j}`} x={M.l + j * cw} y={M.t + i * ch} width={cw - gap + (gap ? 0 : 0.6)} height={ch - gap + (gap ? 0 : 0.6)} fill={scaleColour(v, lo, hi, s.scale, dark, s.reverse)}
              onMouseMove={(e) => move(e, <><strong>{s.rows[i]}</strong><div className="muted">{s.cols[j]}</div>
                <div>{s.zLabel}: <strong>{s.valueText?.[i]?.[j] ?? fmt(v)}</strong></div>{lines(s.rowTooltips?.[i])}</>)}
              onMouseLeave={() => setTip(null)} />)))}
          {s.cellText && cw >= 26 && ch >= 14 && s.values.map((r, i) => r.map((v, j) => (
            <text key={`t${i}-${j}`} x={M.l + j * cw + cw / 2} y={M.t + i * ch + ch / 2 + 4} textAnchor="middle" pointerEvents="none"
              fill={v !== null && Math.abs(v - (s.scale === "diverging" ? 0 : lo)) > 0.6 * Math.max(Math.abs(hi), Math.abs(lo)) ? "#fff" : C.text}>{s.valueText?.[i]?.[j] ?? fmt(v)}</text>)))}
          {(ch >= 8 || s.compactAxes) && s.rows.map((r, i) => i % rowEvery !== 0 ? null : <text key={r + i} x={M.l - annRows.length * 14 - 5} y={M.t + i * ch + ch / 2 + 4} textAnchor="end" fill={C.text} fontSize={ch < 12 ? 9 : 11}>{r.length > 40 ? r.slice(0, 38) + "…" : r}</text>)}
          {s.cols.map((c, j) => j % colEvery !== 0 ? null : <text key={c + j} transform={`translate(${M.l + j * cw + cw / 2},${M.t + plotH + 8}) rotate(-50)`} textAnchor="end" fill={C.text}>{c.length > 28 ? c.slice(0, 26) + "…" : c}</text>)}
          {/* colour key */}
          {Array.from({ length: 40 }, (_, k) => k / 39).map((t) => (
            <rect key={t} x={M.l + plotW + 20} y={legendY(t) - plotH / 40} width={12} height={plotH / 40 + 0.5} fill={scaleColour(lo + t * (hi - lo), lo, hi, s.scale, dark, s.reverse)} />))}
          {ticks(lo, hi, 4).map((t) => <text key={t} x={M.l + plotW + 36} y={legendY((t - lo) / (hi - lo || 1)) + 4} fill={C.muted}>{tickText(t)}</text>)}
        </svg>
        <Tip tip={tip} />
      </div>
    </div>
  );
}

// ---- Box ---------------------------------------------------------------------------------------------------
function Box({ s, name }: { s: BoxSpec & ChartSpec; name: string }) {
  const { ref, w } = useWidth();
  const svg = useRef<SVGSVGElement>(null);
  const [tip, setTip] = useState<{ x: number; y: number; body: ReactNode; w: number } | null>(null);
  const C = colours();
  const groups = s.colorGroups ? [...new Set(s.colorGroups)] : [];
  let lo = Infinity, hi = -Infinity;
  for (const st of s.stats) if (st) { lo = Math.min(lo, st.min); hi = Math.max(hi, st.max); }
  for (const p of s.points ?? []) { lo = Math.min(lo, p.y); hi = Math.max(hi, p.y); }
  if (!Number.isFinite(lo)) { lo = 0; hi = 1; }
  const pad = (hi - lo) * 0.05 || 1; lo -= pad; hi += pad;
  const n = s.categories.length, longest = Math.max(...s.categories.map((c) => c.length));
  const rot = n > 6 || longest > 10;
  const M = { l: 58, r: 12, t: 8, b: rot ? Math.min(150, 20 + longest * 5.6) : 40 };
  const height = s.height ?? 360, plotW = w - M.l - M.r, plotH = height - M.t - M.b, bw = plotW / n;
  const y = (v: number) => M.t + plotH - ((v - lo) / (hi - lo)) * plotH;
  const col = (i: number) => (s.colorGroups ? groupColor(groups.indexOf(s.colorGroups[i])) : C.accent);
  const move = (e: React.MouseEvent, body: ReactNode) => { const r = ref.current!.getBoundingClientRect(); setTip({ x: e.clientX - r.left, y: e.clientY - r.top, body, w }); };
  return (
    <div>
      <div className="scatter-legend">
        {groups.map((g, i) => <span key={g} className="legend-item"><span className="swatch" style={{ background: groupColor(i) }} />{g}</span>)}
        <span className="spacer" /><button type="button" className="secondary small-btn" onClick={() => savePng(svg.current, name)}>Save view (PNG)</button></div>
      <div ref={ref} className="chart-wrap">
        <svg ref={svg} width={w} height={height} xmlns="http://www.w3.org/2000/svg" style={{ fontFamily: "system-ui, sans-serif", fontSize: 11 }}>
          <rect width={w} height={height} fill={C.surface} />
          {ticks(lo, hi).map((t) => <g key={t}><line x1={M.l} x2={M.l + plotW} y1={y(t)} y2={y(t)} stroke={C.border} /><text x={M.l - 6} y={y(t) + 4} textAnchor="end" fill={C.muted}>{tickText(t)}</text></g>)}
          {s.stats.map((st, i) => {
            if (!st) return null;
            const cx = M.l + (i + 0.5) * bw, hw = Math.min(28, bw * 0.32);
            const body = <><strong>{s.categories[i]}</strong>{s.colorGroups && <div className="muted">{s.colorGroups[i]}</div>}
              <div>max {fmt(st.max)}</div><div>upper quartile {fmt(st.q3)}</div><div>median <strong>{fmt(st.median)}</strong></div>
              <div>lower quartile {fmt(st.q1)}</div><div>min {fmt(st.min)}</div>{st.n !== undefined && <div className="muted">n = {st.n.toLocaleString()}</div>}
              {s.notes?.[i] && <div>{s.notes[i]}</div>}</>;
            return (
              <g key={i} onMouseMove={(e) => move(e, body)} onMouseLeave={() => setTip(null)}>
                <rect x={cx - bw / 2} y={M.t} width={bw} height={plotH} fill="transparent" />
                <line x1={cx} x2={cx} y1={y(st.max)} y2={y(st.min)} stroke={C.muted} />
                <rect x={cx - hw} y={y(st.q3)} width={2 * hw} height={Math.max(1, y(st.q1) - y(st.q3))} fill={col(i)} fillOpacity={0.35} stroke={col(i)} />
                <line x1={cx - hw} x2={cx + hw} y1={y(st.median)} y2={y(st.median)} stroke={C.text} strokeWidth={2} />
              </g>);
          })}
          {(s.refLines ?? []).map((r) => <line key={"r" + r} x1={M.l} x2={M.l + plotW} y1={y(r)} y2={y(r)} stroke={C.muted} strokeDasharray={r === 0 ? undefined : "4 3"} />)}
          {(s.points ?? []).map((p, k) => { const cx = M.l + (p.category + 0.5) * bw + ((k * 7919) % 100 / 100 - 0.5) * Math.min(40, bw * 0.5);
            return <circle key={k} cx={cx} cy={y(p.y)} r={2.6} fill={C.up} fillOpacity={0.8}
              onMouseMove={(e) => move(e, <><strong>{p.label ?? s.categories[p.category]}</strong><div>{fmt(p.y)}</div></>)} onMouseLeave={() => setTip(null)} />; })}
          {s.categories.map((c, i) => <text key={c + i} transform={`translate(${M.l + (i + 0.5) * bw},${M.t + plotH + 12}) rotate(${rot ? -40 : 0})`} textAnchor={rot ? "end" : "middle"} fill={C.text}>{c.length > 26 ? c.slice(0, 24) + "…" : c}</text>)}
          {s.yLabel && <text transform={`translate(14,${M.t + plotH / 2}) rotate(-90)`} textAnchor="middle" fill={C.text} fontSize={12}>{s.yLabel}</text>}
        </svg>
        <Tip tip={tip} />
      </div>
    </div>
  );
}

// ---- Line --------------------------------------------------------------------------------------------------
function Line({ s, name }: { s: LineSpec & ChartSpec; name: string }) {
  const { ref, w } = useWidth();
  const svg = useRef<SVGSVGElement>(null);
  const [hover, setHover] = useState<number | null>(null);
  const [tip, setTip] = useState<{ x: number; y: number; body: ReactNode; w: number } | null>(null);
  const C = colours();
  const groups = [...new Set(s.series.map((x) => x.group ?? x.name))];
  const [hidden, setHidden] = useState<Set<number>>(new Set());
  let x0 = Infinity, x1 = -Infinity, y0 = 0, y1 = -Infinity;
  for (const x of s.series) { for (const v of x.x) { x0 = Math.min(x0, v); x1 = Math.max(x1, v); } for (const v of x.y) { y1 = Math.max(y1, v); y0 = Math.min(y0, v); } }
  if (!Number.isFinite(x0)) { x0 = 0; x1 = 1; y1 = 1; }
  const yspan = (y1 - y0) || 1; y1 += yspan * 0.06; if (y0 < 0) y0 -= yspan * 0.06;
  const M = { l: 58, r: s.xTicks ? 40 : 12, t: 8, b: 40 }, height = s.height ?? 340, plotW = w - M.l - M.r, plotH = height - M.t - M.b;
  const X = (v: number) => M.l + ((v - x0) / (x1 - x0 || 1)) * plotW, Y = (v: number) => M.t + plotH - ((v - y0) / (y1 - y0 || 1)) * plotH;
  return (
    <div>
      <Legend items={groups.map((g, i) => ({ name: g, color: groupColor(i) }))} hidden={hidden}
        toggle={(i) => { const h = new Set(hidden); if (h.has(i)) h.delete(i); else h.add(i); if (h.size < groups.length) setHidden(h); }}
        extra={<button type="button" className="secondary small-btn" onClick={() => savePng(svg.current, name)}>Save view (PNG)</button>} />
      <div ref={ref} className="chart-wrap">
        <svg ref={svg} width={w} height={height} xmlns="http://www.w3.org/2000/svg" style={{ fontFamily: "system-ui, sans-serif", fontSize: 11 }}>
          <rect width={w} height={height} fill={C.surface} />
          {s.shade && <rect x={X(s.shade[0])} y={M.t} width={Math.max(0, X(s.shade[1]) - X(s.shade[0]))} height={plotH} fill={C.border} fillOpacity={0.45} />}
          {(s.xTicks ?? ticks(x0, x1, 6).map((t) => ({ at: t, label: tickText(t) }))).map((t) => <g key={"x" + t.at}><line x1={X(t.at)} x2={X(t.at)} y1={M.t} y2={M.t + plotH} stroke={C.border} /><text x={X(t.at)} y={M.t + plotH + 14} textAnchor="middle" fill={C.muted}>{t.label}</text></g>)}
          {(s.vRefs ?? []).map((r) => <line key={"v" + r} x1={X(r)} x2={X(r)} y1={M.t} y2={M.t + plotH} stroke={C.muted} strokeDasharray="4 3" />)}
          {ticks(y0, y1).map((t) => <g key={"y" + t}><line x1={M.l} x2={M.l + plotW} y1={Y(t)} y2={Y(t)} stroke={C.border} /><text x={M.l - 6} y={Y(t) + 4} textAnchor="end" fill={C.muted}>{tickText(t)}</text></g>)}
          {s.series.map((x, i) => {
            const gi = groups.indexOf(x.group ?? x.name);
            if (hidden.has(gi)) return null;
            const d = x.x.map((v, k) => `${k ? "L" : "M"}${X(v).toFixed(1)},${Y(x.y[k]).toFixed(1)}`).join("");
            const bw = x.width ?? 1.4;
            return <path key={i} d={d} fill="none" stroke={groupColor(gi)} strokeWidth={hover === i ? bw + 1.6 : bw} strokeOpacity={hover === null || hover === i ? (x.width ? 1 : 0.9) : 0.25}
              onMouseMove={(e) => {
                setHover(i); const r = ref.current!.getBoundingClientRect();
                const xv = x0 + ((e.clientX - r.left - M.l) / (plotW || 1)) * (x1 - x0);
                let k = 0; x.x.forEach((v, j) => { if (Math.abs(v - xv) < Math.abs(x.x[k] - xv)) k = j; });
                const near = s.xTicks?.find((t) => Math.abs(t.at - x.x[k]) < 0.06);
                setTip({ x: e.clientX - r.left, y: e.clientY - r.top, w, body: <><strong>{x.name}</strong>{x.group && x.group !== x.name && <div className="muted">{x.group}</div>}
                  {s.valueSuffix !== undefined && <div>{fmt(x.y[k])}{s.valueSuffix}{near ? ` at ${near.label}` : ""}</div>}</> });
              }}
              onMouseLeave={() => { setHover(null); setTip(null); }} style={{ cursor: "pointer" }} />;
          })}
          {(s.refLines ?? []).map((r) => <line key={"r" + r} x1={M.l} x2={M.l + plotW} y1={Y(r)} y2={Y(r)} stroke={C.muted} />)}
          {(s.rug ?? []).map((r, k) => (
            <line key={"g" + k} x1={X(r)} x2={X(r)} y1={M.t + plotH - 14} y2={M.t + plotH} stroke={C.text} strokeOpacity={0.55}
              onMouseMove={(e) => { const b = ref.current!.getBoundingClientRect(); setTip({ x: e.clientX - b.left, y: e.clientY - b.top, w, body: <><strong>{s.rugLabels?.[k]}</strong><div className="muted">rank {r.toLocaleString()}</div></> }); }}
              onMouseLeave={() => setTip(null)} />))}
          {s.xLabel && <text x={M.l + plotW / 2} y={height - 6} textAnchor="middle" fill={C.text} fontSize={12}>{s.xLabel}</text>}
          {s.yLabel && <text transform={`translate(14,${M.t + plotH / 2}) rotate(-90)`} textAnchor="middle" fill={C.text} fontSize={12}>{s.yLabel}</text>}
        </svg>
        <Tip tip={tip} />
      </div>
    </div>
  );
}

// ---- Dot (pathway over-representation) ---------------------------------------------------------------------
function Dot({ s, name }: { s: DotSpec & ChartSpec; name: string }) {
  const { ref, w } = useWidth();
  const svg = useRef<SVGSVGElement>(null);
  const [tip, setTip] = useState<{ x: number; y: number; body: ReactNode; w: number } | null>(null);
  const C = colours();
  const dark = false;  // one light theme
  const n = s.rows.length, longest = Math.max(...s.rows.map((r) => r.length), 4);
  const M = { l: Math.min(330, 12 + longest * 6.4), r: 110, t: 10, b: 40 }, band = 24, height = M.t + M.b + n * band;
  const plotW = w - M.l - M.r;
  let x0 = 0, x1 = Math.max(...s.x, 1) * 1.08;
  if (Math.min(...s.x) < 0) x0 = Math.min(...s.x) * 1.08;
  const X = (v: number) => M.l + ((v - x0) / (x1 - x0)) * plotW;
  const smax = Math.max(...s.size, 1), cmin = Math.min(...s.color), cmax = Math.max(...s.color);
  const r = (v: number) => 3 + 8 * Math.sqrt(v / smax);
  return (
    <div>
      <div className="scatter-legend"><span className="muted small">Dot size: {s.sizeLabel} (largest {smax.toLocaleString()}) · colour: {s.colorLabel}</span>
        <span className="spacer" /><button type="button" className="secondary small-btn" onClick={() => savePng(svg.current, name)}>Save view (PNG)</button></div>
      <div ref={ref} className="chart-wrap">
        <svg ref={svg} width={w} height={height} xmlns="http://www.w3.org/2000/svg" style={{ fontFamily: "system-ui, sans-serif", fontSize: 11 }}>
          <rect width={w} height={height} fill={C.surface} />
          {ticks(x0, x1, 6).map((t) => <g key={t}><line x1={X(t)} x2={X(t)} y1={M.t} y2={M.t + n * band} stroke={C.border} /><text x={X(t)} y={M.t + n * band + 14} textAnchor="middle" fill={C.muted}>{tickText(t)}</text></g>)}
          {s.rows.map((row, i) => (
            <g key={i} onMouseMove={(e) => { const b = ref.current!.getBoundingClientRect(); setTip({ x: e.clientX - b.left, y: e.clientY - b.top, w,
              body: <><strong>{row}</strong><div>{s.xLabel}: <strong>{fmt(s.x[i])}</strong></div><div>{s.sizeLabel}: {s.size[i].toLocaleString()}</div>
                <div>{s.colorLabel}: {fmt(s.color[i])}</div>{lines(s.tooltips?.[i])}</> }); }} onMouseLeave={() => setTip(null)}>
              <rect x={0} y={M.t + i * band} width={w} height={band} fill="transparent" />
              <line x1={M.l} x2={M.l + plotW} y1={M.t + i * band + band / 2} y2={M.t + i * band + band / 2} stroke={C.border} strokeDasharray="2 3" />
              <circle cx={X(s.x[i])} cy={M.t + i * band + band / 2} r={r(s.size[i])} fill={scaleColour(s.color[i], cmin - (cmax - cmin) * 0.3, cmax, "sequential", dark)} stroke={C.text} strokeWidth={0.5} />
              <text x={M.l - 6} y={M.t + i * band + band / 2 + 4} textAnchor="end" fill={C.text}>{row.length > 52 ? row.slice(0, 50) + "…" : row}</text>
            </g>))}
          {s.xLabel && <text x={M.l + plotW / 2} y={height - 6} textAnchor="middle" fill={C.text} fontSize={12}>{s.xLabel}</text>}
          {Array.from({ length: 30 }, (_, k) => k / 29).map((t) => <rect key={t} x={M.l + plotW + 24} y={M.t + (1 - t) * 100} width={12} height={4} fill={scaleColour(cmin + t * (cmax - cmin), cmin - (cmax - cmin) * 0.3, cmax, "sequential", dark)} />)}
          <text x={M.l + plotW + 40} y={M.t + 8} fill={C.muted}>{tickText(cmax)}</text>
          <text x={M.l + plotW + 40} y={M.t + 104} fill={C.muted}>{tickText(cmin)}</text>
        </svg>
        <Tip tip={tip} />
      </div>
    </div>
  );
}

// ---- Scatter (canvas, from Scatter.tsx) --------------------------------------------------------------------
function SpecScatter({ s, name }: { s: ScatterSpec & ChartSpec; name: string }) {
  const [labelled, setLabelled] = useState<Set<number>>(() => new Set(s.labelled ?? []));
  const x = useMemo(() => s.x.map((v) => (v === null ? NaN : v)), [s.x]);
  const y = useMemo(() => s.y.map((v) => (v === null ? NaN : v)), [s.y]);
  const groups = s.groups.map((g, i) => ({ name: g.name, color: themeColour(g.color) ?? groupColor(i), count: s.group.filter((k) => k === i).length }));
  return (
    <Scatter x={x} y={y} group={s.group} groups={groups} radius={s.radius ?? (s.x.length > 5000 ? 1.8 : 2.8)} height={s.height ?? 440}
      label={(i) => s.label?.[i] ?? ""} labelled={labelled}
      onPointClick={s.label ? (i) => { const n = new Set(labelled); if (n.has(i)) n.delete(i); else n.add(i); setLabelled(n); } : undefined}
      xLabel={s.xLabel ?? ""} yLabel={s.yLabel ?? ""} hLines={s.hLines} vLines={s.vLines} diagonal={s.diagonal} fileName={name}
      colorValues={s.colorValues} colorLabel={s.colorLabel} equalAspect={s.equalAspect}
      drawLast={(i) => !s.noBackground && s.groups.length > 1 && s.group[i] !== s.groups.length - 1}
      tooltip={(i) => (<>{s.label && <strong>{s.label[i]}</strong>}
        {(s.fields ?? []).map((f) => <div key={f.name}><span className="muted">{f.name}:</span> {typeof f.values[i] === "number" ? fmt(f.values[i] as number) : String(f.values[i] ?? "–")}</div>)}
        <div className="muted">{groups[s.group[i]]?.name}</div></>)} />
  );
}

// ---- Dot grid (marker dot plot: rows x columns, dot size and colour) ----------------------------------------
function DotGrid({ s, name }: { s: DotGridSpec & ChartSpec; name: string }) {
  const { ref, w } = useWidth();
  const svg = useRef<SVGSVGElement>(null);
  const [tip, setTip] = useState<{ x: number; y: number; body: ReactNode; w: number } | null>(null);
  const C = colours();
  const longRow = Math.max(...s.rows.map((r) => r.length), 3), longCol = Math.max(...s.cols.map((c) => c.length), 3);
  const M = { l: Math.min(240, 10 + longRow * 6.3), r: 20, t: 10, b: Math.min(110, 16 + longCol * 6) };
  const cw = Math.max(14, Math.min(30, (w - M.l - M.r) / s.cols.length)), ch = 24;
  const width = Math.max(w, M.l + cw * s.cols.length + M.r), height = M.t + ch * s.rows.length + M.b;
  let cmin = Infinity, cmax = -Infinity, smax = 0;
  s.color.forEach((r) => r.forEach((v) => { if (v !== null) { cmin = Math.min(cmin, v); cmax = Math.max(cmax, v); } }));
  s.size.forEach((r) => r.forEach((v) => { if (v !== null) smax = Math.max(smax, v); }));
  const rad = (v: number | null) => (v === null || v <= 0 ? 0 : 1.5 + (Math.min(cw, ch) / 2 - 2) * Math.sqrt(v / (smax || 1)));
  return (
    <div>
      <div className="scatter-legend"><span className="muted small">Dot size: {s.sizeLabel} · colour: {s.colorLabel}</span>
        <span className="spacer" /><button type="button" className="secondary small-btn" onClick={() => savePng(svg.current, name)}>Save view (PNG)</button></div>
      <div ref={ref} className="chart-wrap" style={{ overflowX: "auto" }}>
        <svg ref={svg} width={width} height={height} xmlns="http://www.w3.org/2000/svg" style={{ fontFamily: "system-ui, sans-serif", fontSize: 11 }}>
          <rect width={width} height={height} fill={C.surface} />
          {s.rows.map((r, i) => <g key={r}>
            <line x1={M.l} x2={M.l + cw * s.cols.length} y1={M.t + i * ch + ch / 2} y2={M.t + i * ch + ch / 2} stroke={C.border} />
            <text x={M.l - 6} y={M.t + i * ch + ch / 2 + 4} textAnchor="end" fill={C.text}>{r}</text></g>)}
          {s.cols.map((c, j) => <text key={c} transform={`translate(${M.l + j * cw + cw / 2},${M.t + ch * s.rows.length + 8}) rotate(-55)`} textAnchor="end" fill={C.text}>{c}</text>)}
          {s.size.map((r, i) => r.map((v, j) => (
            <circle key={`${i}-${j}`} cx={M.l + j * cw + cw / 2} cy={M.t + i * ch + ch / 2} r={rad(v)}
              fill={scaleColour(s.color[i][j], cmin, cmax, "sequential", false)} stroke={C.text} strokeWidth={0.4}
              onMouseMove={(e) => { const b = ref.current!.getBoundingClientRect(); setTip({ x: e.clientX - b.left, y: e.clientY - b.top, w,
                body: <><strong>{s.cols[j]}</strong> <span className="muted">in</span> <strong>{s.rows[i]}</strong>
                  <div>{s.sizeLabel}: {fmt(v)}</div><div>{s.colorLabel}: {fmt(s.color[i][j])}</div>{s.text?.[i]?.[j] && <div className="muted">{s.text[i][j]}</div>}</> }); }}
              onMouseLeave={() => setTip(null)} />)))}
        </svg>
        <Tip tip={tip} />
      </div>
    </div>
  );
}

// ---- Small multiples: one small chart per item -------------------------------------------------------------
function Grid({ s, name, source }: { s: GridSpec & ChartSpec; name: string; source?: string }) {
  return (
    <div className="chart-grid">
      {s.items.map((it) => (
        <div key={it.name} className="chart-grid-item">
          <strong className="small">{it.name}</strong>
          <Chart spec={{ ...it.spec, height: it.spec.height ?? 260 }} name={`${name}_${it.name.replace(/[^A-Za-z0-9]+/g, "_")}`} source={source} />
        </div>))}
    </div>
  );
}

function Panels({ s, name, source }: { s: PanelsSpec & ChartSpec; name: string; source?: string }) {
  const [i, setI] = useState(0);
  const p = s.panels[Math.min(i, s.panels.length - 1)];
  return (
    <div>
      <label className="small" style={{ display: "inline-block", marginBottom: 6 }}>{s.label}{" "}
        <select value={i} onChange={(e) => setI(Number(e.target.value))}>{s.panels.map((x, k) => <option key={k} value={k}>{x.name}</option>)}</select></label>
      <Chart key={i} spec={p.spec} name={`${name}_${p.name.replace(/[^A-Za-z0-9]+/g, "_")}`} source={source} />
    </div>
  );
}

// UMAP data (every cell) is fetched once per analysis and shared by the figures that use it
const umapCache = new Map<string, Promise<UmapPoints>>();
function UmapFromServer({ s, source }: { s: UmapSpec; source?: string }) {
  const [data, setData] = useState<UmapPoints | null>(null);
  const url = source?.match(/^(.*\/api\/sc\/jobs\/[^/]+)\//)?.[1];
  useEffect(() => {
    if (!url) return;
    if (!umapCache.has(url)) umapCache.set(url, fetch(`${url}/plot/umap`).then((r) => { if (!r.ok) throw new Error(String(r.status)); return r.json(); }));
    umapCache.get(url)!.then(setData).catch(() => umapCache.delete(url));
  }, [url]);
  if (!data) return <p className="muted"><span className="spinner" /> Loading the cells…</p>;
  return <UmapPlot data={data} initial={s.colourBy} height={460} />;
}

export default function Chart({ spec, name, source }: { spec: ChartSpec; name: string; source?: string }) {
  let body: ReactNode;
  switch (spec.type) {
    case "panels": body = <Panels s={spec} name={name} source={source} />; break;
    case "dotgrid": body = <DotGrid s={spec} name={name} />; break;
    case "grid": body = <Grid s={spec} name={name} source={source} />; break;
    case "message": body = <p className="notice info" style={{ margin: 0 }}>{spec.text}</p>; break;
    case "umap": body = <UmapFromServer s={spec} source={source} />; break;
    case "bar": body = <Bar s={spec} name={name} />; break;
    case "heatmap": body = <Heatmap s={spec} name={name} />; break;
    case "box": body = <Box s={spec} name={name} />; break;
    case "line": body = <Line s={spec} name={name} />; break;
    case "dot": body = <Dot s={spec} name={name} />; break;
    case "scatter": body = <SpecScatter s={spec} name={name} />; break;
    default: body = null;
  }
  return (
    <div className="chart">
      {body}
      {spec.note && <p className="muted small" style={{ margin: "4px 0 0" }}>{spec.note}</p>}
    </div>
  );
}
