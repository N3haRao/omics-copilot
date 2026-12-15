import { useExplainFigure } from "./Copilot";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

// A canvas scatter plot for the interactive figures (volcano, MA, PCA, UMAP): hover for a point's details, drag a box
// to zoom (double-click or "Reset zoom" to go back), click a point to label it, click a legend entry to hide that
// group, and save the current view as a PNG. Canvas rather than SVG so 100,000 cells stay smooth.

export type ScatterGroup = { name: string; color: string; count?: number };

type Props = {
  x: ArrayLike<number>;
  y: ArrayLike<number>;
  group: ArrayLike<number>;          // index into groups, per point
  groups: ScatterGroup[];
  label: (i: number) => string;
  tooltip: (i: number) => ReactNode;
  labelled?: Set<number>;            // points that carry a text label
  onPointClick?: (i: number) => void;
  xLabel: string;
  yLabel: string;
  hLines?: number[];
  vLines?: number[];
  diagonal?: boolean;                // dashed y = x line
  radius?: number;
  alpha?: number;
  height?: number;
  equalAspect?: boolean;             // same scale on both axes (UMAP)
  groupLabels?: boolean;             // write each group's name at its centre (cell types on a UMAP)
  drawLast?: (i: number) => boolean; // drawn on top (e.g. significant genes over the grey cloud)
  colorValues?: ArrayLike<number | null>; // colour each point by a number (expression, % mito) instead of its group
  colorLabel?: string;
  fileName?: string;
  note?: ReactNode;
  explainTitle?: string;             // show an "Explain" button: PoleStarAI explains this plot from what it shows
  explainCaption?: string;
};

type Domain = { x0: number; x1: number; y0: number; y1: number };
const M = { l: 58, r: 14, t: 12, b: 44 };

export const PALETTE = ["#0072b2", "#d55e00", "#009e73", "#cc79a7", "#e69f00", "#56b4e9", "#8c564b", "#7f7f7f",
  "#b8a000", "#17becf", "#9467bd", "#2ca02c", "#ff7f0e", "#1f77b4", "#e377c2", "#bcbd22", "#8dd3c7", "#fb8072",
  "#80b1d3", "#fdb462", "#b3de69", "#bc80bd", "#ccebc5", "#ffed6f"];

// Chart colours come from the theme (styles.css: --chart-1 ... --chart-12, --up, --down, --chart-ns), read once a second
let themeCache = { t: 0, chart: [] as string[], named: {} as Record<string, string> };
function theme() {
  if (Date.now() - themeCache.t < 1000) return themeCache;
  const st = getComputedStyle(document.documentElement);
  const v = (n: string) => st.getPropertyValue(n).trim();
  const chart = Array.from({ length: 12 }, (_, i) => v(`--chart-${i + 1}`) || PALETTE[i]);
  themeCache = { t: Date.now(), chart, named: { up: v("--up") || "#d55e00", down: v("--down") || "#0072b2", ns: v("--chart-ns") || "#9aa5b4" } };
  return themeCache;
}
export const groupColor = (i: number) => { const c = theme().chart; return c[i % c.length]; };

// Colours the server puts in chart descriptions (backend/app/figspecs.py) map to the theme's colours
const SERVER_COLOURS: Record<string, string> = {
  "#d55e00": "up", "#0072b2": "down", "#9aa5b4": "ns", "#c3c2b7": "ns", "#cccccc": "ns",
  "#009e73": "c3", "#cc79a7": "c4", "#e69f00": "c5", "#56b4e9": "c6", "#8c564b": "c7", "#7f7f7f": "c8",
  "#b8a000": "c9", "#17becf": "c10", "#9467bd": "c11", "#2ca02c": "c12", "#2a78d6": "c1", "#eb6834": "c2", "#1baf7a": "c3",
};
export function themeColour(c: string | undefined): string | undefined {
  if (!c) return c;
  const k = SERVER_COLOURS[c.toLowerCase()];
  if (!k) return c;
  const t = theme();
  return k.startsWith("c") ? t.chart[Number(k.slice(1)) - 1] : t.named[k];
}

function hexRgb(h: string): number[] {
  const x = h.replace("#", "");
  return /^[0-9a-f]{6}$/i.test(x) ? [0, 2, 4].map((i) => parseInt(x.slice(i, i + 2), 16)) : [128, 128, 128];
}

function cssVar(name: string, fallback: string) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

function ticks(a: number, b: number, n = 6): number[] {
  const span = b - a;
  if (!(span > 0)) return [a];
  const step0 = span / n;
  const mag = 10 ** Math.floor(Math.log10(step0));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n) ?? 10 * mag;
  const out: number[] = [];
  for (let v = Math.ceil(a / step) * step; v <= b + step * 1e-9; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : v);
  return out;
}
const fmtTick = (v: number) => (Math.abs(v) >= 1e4 || (Math.abs(v) < 1e-2 && v !== 0) ? v.toExponential(0) : String(+v.toFixed(3)));

/** What this scatter plot shows, for the "Explain" button (only numbers that are on the plot). */
function scatterSummary(p: Props): string {
  const n = p.x.length;
  const f = (v: number) => (!Number.isFinite(v) ? "NA" : Math.abs(v) !== 0 && (Math.abs(v) < 1e-3 || Math.abs(v) >= 1e5) ? v.toExponential(2) : String(Number(v.toPrecision(3))));
  const out = [`Scatter plot of ${n.toLocaleString()} points; x axis: ${p.xLabel}; y axis: ${p.yLabel}.`,
    "Groups: " + p.groups.map((g, i) => `${g.name} (${g.count ?? Array.from(p.group).filter((x) => x === i).length})`).join("; ") + "."];
  if (p.hLines?.length) out.push(`Dashed horizontal line(s) at y = ${p.hLines.map(f).join(", ")}.`);
  if (p.vLines?.length) out.push(`Dashed vertical line(s) at x = ${p.vLines.map(f).join(", ")}.`);
  if (p.colorLabel) out.push(`Colour shows ${p.colorLabel}.`);
  const lab = p.labelled ? [...p.labelled].slice(0, 15) : [];
  if (lab.length) {
    out.push("Labelled points (name: x, y, group):");
    for (const i of lab) out.push(`- ${p.label(i)}: ${f(p.x[i])}, ${f(p.y[i])}, ${p.groups[p.group[i]]?.name ?? ""}`);
  }
  if (p.groupLabels) {
    out.push("Where each group sits (centre x, y):");
    p.groups.slice(0, 30).forEach((g, gi) => {
      let sx = 0, sy = 0, k = 0;
      for (let i = 0; i < n; i++) if (p.group[i] === gi && Number.isFinite(p.x[i]) && Number.isFinite(p.y[i])) { sx += p.x[i]; sy += p.y[i]; k++; }
      if (k) out.push(`- ${g.name}: ${f(sx / k)}, ${f(sy / k)}`);
    });
  }
  return out.join("\n").slice(0, 4000);
}

export default function Scatter(p: Props) {
  const explainFigure = useExplainFigure();
  const wrap = useRef<HTMLDivElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const overlay = useRef<HTMLCanvasElement>(null);
  const [width, setWidth] = useState(600);
  const height = p.height ?? 440;
  const [zoom, setZoom] = useState<Domain | null>(null);
  const [hidden, setHidden] = useState<Set<number>>(new Set());
  const [hover, setHover] = useState<{ i: number; px: number; py: number } | null>(null);
  const [drag, setDrag] = useState<{ x0: number; y0: number; x1: number; y1: number } | null>(null);
  const [scheme, setScheme] = useState(0);
  const n = p.x.length;

  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setWidth(Math.max(280, el.clientWidth)));
    ro.observe(el);
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const on = () => setScheme((s) => s + 1);
    mq.addEventListener("change", on);
    return () => { ro.disconnect(); mq.removeEventListener("change", on); };
  }, []);

  // the full extent of the data, padded a little
  const full = useMemo<Domain>(() => {
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    for (let i = 0; i < n; i++) {
      const a = p.x[i], b = p.y[i];
      if (!Number.isFinite(a) || !Number.isFinite(b)) continue;
      if (a < x0) x0 = a; if (a > x1) x1 = a; if (b < y0) y0 = b; if (b > y1) y1 = b;
    }
    if (!Number.isFinite(x0)) return { x0: 0, x1: 1, y0: 0, y1: 1 };
    for (const v of p.vLines ?? []) { x0 = Math.min(x0, v); x1 = Math.max(x1, v); }
    for (const v of p.hLines ?? []) { y0 = Math.min(y0, v); y1 = Math.max(y1, v); }
    // a little room around the points, more at the top for labels
    const px = (x1 - x0 || 1) * 0.04, py = (y1 - y0 || 1) * 0.04;
    return { x0: x0 - px, x1: x1 + px, y0: y0 - py, y1: y1 + 2.5 * py };
  }, [p.x, p.y, n, p.vLines, p.hLines]);

  const plotW = width - M.l - M.r, plotH = height - M.t - M.b;
  const dom = useMemo<Domain>(() => {
    const d = zoom ?? full;
    if (!p.equalAspect) return d;
    // keep one unit the same length on both axes, centred on the requested view
    const ux = (d.x1 - d.x0) / plotW, uy = (d.y1 - d.y0) / plotH, u = Math.max(ux, uy);
    const cx = (d.x0 + d.x1) / 2, cy = (d.y0 + d.y1) / 2;
    return { x0: cx - (u * plotW) / 2, x1: cx + (u * plotW) / 2, y0: cy - (u * plotH) / 2, y1: cy + (u * plotH) / 2 };
  }, [zoom, full, p.equalAspect, plotW, plotH]);

  const sx = useCallback((v: number) => M.l + ((v - dom.x0) / (dom.x1 - dom.x0)) * plotW, [dom, plotW]);
  const sy = useCallback((v: number) => M.t + plotH - ((v - dom.y0) / (dom.y1 - dom.y0)) * plotH, [dom, plotH]);

  // drawing order: background points first, highlighted ones last
  // colour by value: low to high along the theme's heat scale, highest drawn last
  const cv = useMemo(() => {
    if (!p.colorValues) return null;
    let lo = Infinity, hi = -Infinity;
    for (let i = 0; i < n; i++) { const v = p.colorValues[i]; if (v !== null && Number.isFinite(v)) { lo = Math.min(lo, v as number); hi = Math.max(hi, v as number); } }
    if (!Number.isFinite(lo)) { lo = 0; hi = 1; }
    const a = hexRgb(cssVar("--heat-low", "#f4f1fb")), b = hexRgb(cssVar("--heat-high", "#4b3f99")), mid = hexRgb(cssVar("--heat-up", "#e0795f"));
    const col = (v: number | null) => {
      if (v === null || !Number.isFinite(v)) return "rgba(160,160,175,0.35)";
      const t = hi > lo ? (v - lo) / (hi - lo) : 0;
      const c = t < 0.5 ? a.map((x, k) => x + (b[k] - x) * t * 1.4) : b.map((x, k) => x + (mid[k] - x) * (t - 0.5) * 2);
      return `rgb(${c.map((x) => Math.round(Math.max(0, Math.min(255, x)))).join(",")})`;
    };
    return { lo, hi, col };
  }, [p.colorValues, n]);

  const order = useMemo(() => {
    const first: number[] = [], last: number[] = [];
    for (let i = 0; i < n; i++) (p.drawLast?.(i) ? last : first).push(i);
    if (p.colorValues) {
      const cvv = p.colorValues;
      return first.concat(last).sort((x, y) => ((cvv[x] ?? -Infinity) as number) - ((cvv[y] ?? -Infinity) as number));
    }
    return first.concat(last);
  }, [n, p.drawLast, p.colorValues]);

  // a grid of the visible points, for finding the one under the mouse quickly
  const grid = useMemo(() => {
    const cell = 12, cols = Math.ceil(width / cell) + 1;
    const g = new Map<number, number[]>();
    for (let i = 0; i < n; i++) {
      const a = p.x[i], b = p.y[i];
      if (!Number.isFinite(a) || !Number.isFinite(b) || hidden.has(p.group[i])) continue;
      const X = sx(a), Y = sy(b);
      if (X < M.l || X > M.l + plotW || Y < M.t || Y > M.t + plotH) continue;
      const k = Math.floor(Y / cell) * cols + Math.floor(X / cell);
      const arr = g.get(k);
      if (arr) arr.push(i); else g.set(k, [i]);
    }
    return { g, cell, cols };
  }, [n, p.x, p.y, p.group, hidden, sx, sy, width, plotW, plotH]);

  const nearest = useCallback((X: number, Y: number): number | null => {
    const { g, cell, cols } = grid;
    let best: number | null = null, bd = 10 * 10;
    const cx = Math.floor(X / cell), cy = Math.floor(Y / cell);
    for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
      for (const i of g.get((cy + dy) * cols + cx + dx) ?? []) {
        const d = (sx(p.x[i]) - X) ** 2 + (sy(p.y[i]) - Y) ** 2;
        if (d <= bd) { bd = d; best = i; }
      }
    }
    return best;
  }, [grid, sx, sy, p.x, p.y]);

  // ---- draw
  useEffect(() => {
    const c = canvas.current;
    if (!c) return;
    const dpr = window.devicePixelRatio || 1;
    c.width = Math.round(width * dpr); c.height = Math.round(height * dpr);
    c.style.width = `${width}px`; c.style.height = `${height}px`;
    const ctx = c.getContext("2d")!;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const text = cssVar("--text", "#1c2430"), muted = cssVar("--muted", "#5b6676"), border = cssVar("--border", "#dde1e7");
    const surface = cssVar("--surface", "#ffffff");
    ctx.fillStyle = surface; ctx.fillRect(0, 0, width, height);
    ctx.font = "11px system-ui, sans-serif";

    // grid and axes
    const xt = ticks(dom.x0, dom.x1), yt = ticks(dom.y0, dom.y1, 5);
    ctx.strokeStyle = border; ctx.lineWidth = 1; ctx.fillStyle = muted;
    ctx.textAlign = "center"; ctx.textBaseline = "top";
    for (const v of xt) { const X = Math.round(sx(v)) + 0.5; ctx.globalAlpha = 0.6; ctx.beginPath(); ctx.moveTo(X, M.t); ctx.lineTo(X, M.t + plotH); ctx.stroke(); ctx.globalAlpha = 1; ctx.fillText(fmtTick(v), X, M.t + plotH + 5); }
    ctx.textAlign = "right"; ctx.textBaseline = "middle";
    for (const v of yt) { const Y = Math.round(sy(v)) + 0.5; ctx.globalAlpha = 0.6; ctx.beginPath(); ctx.moveTo(M.l, Y); ctx.lineTo(M.l + plotW, Y); ctx.stroke(); ctx.globalAlpha = 1; ctx.fillText(fmtTick(v), M.l - 6, Y); }
    ctx.strokeStyle = muted; ctx.strokeRect(M.l + 0.5, M.t + 0.5, plotW, plotH);
    ctx.fillStyle = text; ctx.font = "12px system-ui, sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "alphabetic";
    ctx.fillText(p.xLabel, M.l + plotW / 2, height - 8);
    ctx.save(); ctx.translate(14, M.t + plotH / 2); ctx.rotate(-Math.PI / 2); ctx.fillText(p.yLabel, 0, 0); ctx.restore();

    ctx.save();
    ctx.beginPath(); ctx.rect(M.l, M.t, plotW, plotH); ctx.clip();
    // cut-off lines
    ctx.setLineDash([4, 4]); ctx.strokeStyle = muted;
    for (const v of p.vLines ?? []) { const X = sx(v); ctx.beginPath(); ctx.moveTo(X, M.t); ctx.lineTo(X, M.t + plotH); ctx.stroke(); }
    for (const v of p.hLines ?? []) { const Y = sy(v); ctx.beginPath(); ctx.moveTo(M.l, Y); ctx.lineTo(M.l + plotW, Y); ctx.stroke(); }
    if (p.diagonal) {
      const a = Math.min(dom.x0, dom.y0), b = Math.max(dom.x1, dom.y1);
      ctx.beginPath(); ctx.moveTo(sx(a), sy(a)); ctx.lineTo(sx(b), sy(b)); ctx.stroke();
    }
    ctx.setLineDash([]);

    // points
    const r = p.radius ?? 2.5;
    ctx.globalAlpha = p.alpha ?? 0.75;
    let lastColor = "";
    for (const i of order) {
      const gi = p.group[i];
      if (hidden.has(gi)) continue;
      const a = p.x[i], b = p.y[i];
      if (!Number.isFinite(a) || !Number.isFinite(b)) continue;
      const col = cv ? cv.col(p.colorValues![i] as number | null) : themeColour(p.groups[gi]?.color) ?? muted;
      if (col !== lastColor) { ctx.fillStyle = col; lastColor = col; }
      if (r < 1.6) ctx.fillRect(sx(a) - r, sy(b) - r, 2 * r, 2 * r);
      else { ctx.beginPath(); ctx.arc(sx(a), sy(b), r, 0, Math.PI * 2); ctx.fill(); }
    }
    ctx.globalAlpha = 1;

    // group names at their centre (median of the visible points)
    if (p.groupLabels) {
      const xs = new Map<number, number[]>(), ys = new Map<number, number[]>();
      for (let i = 0; i < n; i++) {
        const gi = p.group[i];
        if (hidden.has(gi) || !Number.isFinite(p.x[i])) continue;
        (xs.get(gi) ?? xs.set(gi, []).get(gi)!).push(p.x[i]); (ys.get(gi) ?? ys.set(gi, []).get(gi)!).push(p.y[i]);
      }
      const med = (v: number[]) => { const s = [...v].sort((a, b) => a - b); return s[Math.floor(s.length / 2)]; };
      ctx.font = "600 12px system-ui, sans-serif"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
      for (const [gi, v] of xs) {
        const X = sx(med(v)), Y = sy(med(ys.get(gi)!)), name = p.groups[gi]?.name ?? "";
        ctx.lineWidth = 3; ctx.strokeStyle = surface; ctx.strokeText(name, X, Y); ctx.fillStyle = text; ctx.fillText(name, X, Y);
      }
    }

    // labelled points: ring, then the name, skipping names that would overlap
    const inView = (i: number) => p.x[i] >= dom.x0 && p.x[i] <= dom.x1 && p.y[i] >= dom.y0 && p.y[i] <= dom.y1;
    const lab = [...(p.labelled ?? [])].filter((i) => !hidden.has(p.group[i]) && Number.isFinite(p.x[i]) && Number.isFinite(p.y[i]) && inView(i));
    const boxes: [number, number, number, number][] = [];
    ctx.font = "600 11px system-ui, sans-serif"; ctx.textBaseline = "middle";
    for (const i of lab) {
      const X = sx(p.x[i]), Y = sy(p.y[i]);
      ctx.lineWidth = 1.5; ctx.strokeStyle = text; ctx.beginPath(); ctx.arc(X, Y, r + 2, 0, Math.PI * 2); ctx.stroke();
    }
    for (const i of lab) {
      const X = sx(p.x[i]), Y = sy(p.y[i]), name = p.label(i), w = ctx.measureText(name).width;
      const right = X < M.l + plotW - w - 16, h = right ? 8 : -8 - w;
      // above the point unless that leaves the plot
      const tries: [number, number][] = (Y - M.t < 26 ? [10, 22, -10, -22] : [-10, 10, -22, 22]).map((dy) => [h, dy]);
      for (const [dx, dy] of tries) {
        const bx = X + dx, by = Y + dy - 7, box: [number, number, number, number] = [bx - 2, by, bx + w + 2, by + 14];
        if (boxes.some((o) => box[0] < o[2] && box[2] > o[0] && box[1] < o[3] && box[3] > o[1])) continue;
        boxes.push(box);
        ctx.strokeStyle = muted; ctx.lineWidth = 0.8; ctx.beginPath(); ctx.moveTo(X, Y); ctx.lineTo(right ? bx - 1 : bx + w + 1, Y + dy); ctx.stroke();
        ctx.textAlign = "left"; ctx.lineWidth = 3; ctx.strokeStyle = surface; ctx.strokeText(name, bx, Y + dy);
        ctx.fillStyle = text; ctx.fillText(name, bx, Y + dy);
        break;
      }
    }
    ctx.restore();
  }, [width, height, dom, sx, sy, order, hidden, p.labelled, p.groups, p.group, p.x, p.y, p.label,
      p.xLabel, p.yLabel, p.hLines, p.vLines, p.diagonal, cv, p.colorValues, p.radius, p.alpha, p.groupLabels, n, plotW, plotH, scheme]);

  // hover ring and zoom box on a layer of their own, so moving the mouse does not redraw every point
  useEffect(() => {
    const c = overlay.current;
    if (!c) return;
    const dpr = window.devicePixelRatio || 1;
    if (c.width !== Math.round(width * dpr) || c.height !== Math.round(height * dpr)) {
      c.width = Math.round(width * dpr); c.height = Math.round(height * dpr);
      c.style.width = `${width}px`; c.style.height = `${height}px`;
    }
    const ctx = c.getContext("2d")!;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    if (hover && !drag) {
      ctx.lineWidth = 2; ctx.strokeStyle = cssVar("--text", "#1c2430");
      ctx.beginPath(); ctx.arc(sx(p.x[hover.i]), sy(p.y[hover.i]), (p.radius ?? 2.5) + 3, 0, Math.PI * 2); ctx.stroke();
    }
    if (drag) {
      ctx.fillStyle = cssVar("--accent", "#1f6feb"); ctx.globalAlpha = 0.15;
      const x = Math.min(drag.x0, drag.x1), y = Math.min(drag.y0, drag.y1);
      ctx.fillRect(x, y, Math.abs(drag.x1 - drag.x0), Math.abs(drag.y1 - drag.y0)); ctx.globalAlpha = 1;
    }
  }, [hover, drag, width, height, sx, sy, p.x, p.y, p.radius, scheme]);

  // ---- mouse
  const pos = (e: React.MouseEvent) => { const b = overlay.current!.getBoundingClientRect(); return { X: e.clientX - b.left, Y: e.clientY - b.top }; };
  const onMove = (e: React.MouseEvent) => {
    const { X, Y } = pos(e);
    if (drag) { setDrag({ ...drag, x1: X, y1: Y }); return; }
    const i = nearest(X, Y);
    setHover(i === null ? null : { i, px: X, py: Y });
  };
  const onDown = (e: React.MouseEvent) => { if (e.button !== 0) return; const { X, Y } = pos(e); setDrag({ x0: X, y0: Y, x1: X, y1: Y }); };
  const onUp = (e: React.MouseEvent) => {
    if (!drag) return;
    const { X, Y } = pos(e);
    setDrag(null);
    if (Math.abs(X - drag.x0) < 5 && Math.abs(Y - drag.y0) < 5) {
      const i = nearest(X, Y);
      if (i !== null) p.onPointClick?.(i);
      return;
    }
    const inv = (px: number, py: number) => ({ x: dom.x0 + ((px - M.l) / plotW) * (dom.x1 - dom.x0), y: dom.y0 + ((M.t + plotH - py) / plotH) * (dom.y1 - dom.y0) });
    const a = inv(drag.x0, drag.y0), b = inv(X, Y);
    setZoom({ x0: Math.min(a.x, b.x), x1: Math.max(a.x, b.x), y0: Math.min(a.y, b.y), y1: Math.max(a.y, b.y) });
    setHover(null);
  };

  const savePng = () => {
    const a = document.createElement("a");
    a.href = canvas.current!.toDataURL("image/png");
    a.download = `${p.fileName ?? "plot"}.png`;
    a.click();
  };
  const toggleGroup = (gi: number) => {
    const s = new Set(hidden);
    if (s.has(gi)) s.delete(gi); else s.add(gi);
    if (s.size >= p.groups.length) return; // keep at least one group visible
    setHidden(s);
  };

  const tipLeft = hover ? Math.min(hover.px + 14, width - 230) : 0;
  const tipTop = hover ? (hover.py > height - 120 ? hover.py - 110 : hover.py + 14) : 0;
  return (
    <div className="scatter">
      <div className="scatter-legend">
        {cv && (
          <span className="gradient-key" title={p.colorLabel}>
            <span className="muted small">{p.colorLabel ?? "value"}</span>
            <span className="small">{fmtTick(cv.lo)}</span>
            <span className="gradient-bar" style={{ background: `linear-gradient(90deg, ${cv.col(cv.lo)}, ${cv.col((cv.lo + cv.hi) / 2)}, ${cv.col(cv.hi)})` }} />
            <span className="small">{fmtTick(cv.hi)}</span>
          </span>
        )}
        {p.groups.map((g, gi) => (
          <button key={gi} type="button" className={`legend-item${hidden.has(gi) ? " off" : ""}`} onClick={() => toggleGroup(gi)}
            title={hidden.has(gi) ? "Show" : "Hide"} aria-pressed={!hidden.has(gi)}>
            <span className="swatch" style={{ background: themeColour(g.color) }} />{g.name}{g.count !== undefined && <span className="muted"> ({g.count.toLocaleString()})</span>}
          </button>))}
        <span className="spacer" />
        {zoom && <button type="button" className="secondary small-btn" onClick={() => setZoom(null)}>Reset zoom</button>}
        {p.explainTitle && <button type="button" className="secondary small-btn explain-btn" title="PoleStarAI explains this figure in plain words"
          onClick={() => explainFigure({ title: p.explainTitle!, caption: p.explainCaption, summary: scatterSummary(p) })}>✦ Explain</button>}
        <button type="button" className="secondary small-btn" onClick={savePng} title="Save this view as a PNG">Save view (PNG)</button>
      </div>
      <div ref={wrap} className="scatter-canvas" style={{ height }}>
        <canvas ref={canvas} aria-hidden="true" />
        <canvas ref={overlay} className="scatter-overlay" onMouseMove={onMove} onMouseDown={onDown} onMouseUp={onUp}
          onMouseLeave={() => { setHover(null); setDrag(null); }} onDoubleClick={() => setZoom(null)}
          style={{ cursor: hover ? "pointer" : "crosshair" }} role="img" aria-label={`${p.yLabel} against ${p.xLabel}`} />
        {hover && !drag && <div className="scatter-tip" style={{ left: tipLeft, top: tipTop }}>{p.tooltip(hover.i)}</div>}
      </div>
      <p className="muted small" style={{ margin: "4px 0 0" }}>
        Hover over a point for details · drag a box to zoom, double-click to zoom out{p.onPointClick ? " · click a point to label it" : ""} · click a legend entry to hide it.
        {p.note && <> {p.note}</>}
      </p>
    </div>
  );
}
