import { useExplainFigure } from "./Copilot";
import { summarizeChart } from "../explain";
import { Component, useEffect, useRef, useState, type ReactNode } from "react";
import Chart, { type ChartSpec } from "./Chart";

// One code bank figure: the interactive version when the server can build it from the figure's table, with the
// code bank's own PNG one click away (and always downloadable, for papers). The chart data is fetched when the card
// scrolls into view.

export type FigureItem = { key: string; title: string; caption?: string; png: string; download: string };

const specUrl = (png: string) => png.replace("/files/", "/figspec/");

// A chart that fails to draw (unexpected data) shows the code bank's image instead of breaking the page
class Fallback extends Component<{ fallback: ReactNode; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch(e: unknown) { console.warn("Interactive figure failed; showing the image instead.", e); }
  render() { return this.state.failed ? this.props.fallback : this.props.children; }
}

export function FigureCard({ f }: { f: FigureItem }) {
  const ref = useRef<HTMLElement>(null);
  const [visible, setVisible] = useState(false);
  const [spec, setSpec] = useState<ChartSpec | null | undefined>(undefined);
  const [mode, setMode] = useState<"chart" | "image">("chart");
  const [zoom, setZoom] = useState(false);
  const explain = useExplainFigure();

  useEffect(() => {
    const el = ref.current;
    if (!el || visible) return;
    if (!("IntersectionObserver" in window)) { setVisible(true); return; }
    const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) setVisible(true); }, { rootMargin: "300px" });
    io.observe(el);
    return () => io.disconnect();
  }, [visible]);

  useEffect(() => {
    if (!visible) return;
    let live = true;
    fetch(specUrl(f.png)).then((r) => (r.ok ? r.json() : { spec: null })).then((d) => { if (live) setSpec(d.spec ?? null); })
      .catch(() => { if (live) setSpec(null); });
    return () => { live = false; };
  }, [visible, f.png]);

  const showChart = spec && mode === "chart";
  return (
    <figure className={`figure-card${showChart ? " interactive" : ""}`} ref={ref}>
      <div className="figure-head">
        <strong>{f.title}</strong>
        <span className="spacer" />
        {spec && (
          <div className="seg" role="group" aria-label="Figure view">
            <button type="button" className={mode === "chart" ? "on" : ""} onClick={() => setMode("chart")}>Interactive</button>
            <button type="button" className={mode === "image" ? "on" : ""} onClick={() => setMode("image")}>Code bank figure</button>
          </div>
        )}
        <ExplainButton onClick={() => explain({ title: f.title, caption: f.caption, summary: spec ? summarizeChart(spec) : `A static figure. ${f.caption ?? ""}` })} />
        <a className="small" href={f.download} title="The code bank's figure (PNG), for papers">PNG</a>
      </div>
      {showChart ? <Fallback fallback={<img src={f.png} alt={f.title} />}><Chart spec={spec} name={f.key.replace(/\.png$/, "").replace(/[^A-Za-z0-9]+/g, "_")} source={f.png} /></Fallback>
        : spec !== undefined ? <img src={f.png} alt={f.title} loading="lazy" onClick={() => setZoom(true)} title="Click to enlarge" />
        : <div className="figure-placeholder muted small"><span className="spinner" /> Loading…</div>}
      {f.caption && <figcaption>{f.caption}</figcaption>}
      {zoom && <div className="lightbox" onClick={() => setZoom(false)} role="dialog" aria-label="Enlarged figure"><img src={f.png} alt="" /></div>}
    </figure>
  );
}

export function FigureCards({ items, empty }: { items: FigureItem[]; empty?: string }) {
  if (!items.length) return empty ? <p className="muted">{empty}</p> : null;
  return <div className="figure-cards">{items.map((f) => <FigureCard key={f.key} f={f} />)}</div>;
}

/** A new figure the site builds (not one of the code bank's): `/api/.../viz/<name>?params`, redrawn when params change. */
export function VizCard({ url, params = {}, title, caption, controls, wait, name }: {
  url: string; params?: Record<string, string>; title: string; caption?: string; controls?: ReactNode; wait?: string; name: string;
}) {
  const [spec, setSpec] = useState<ChartSpec | null | undefined>(undefined);
  const [reason, setReason] = useState("");
  const explain = useExplainFigure();
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString();
  const ready = !wait;
  useEffect(() => {
    if (!ready) { setSpec(null); return; }
    let live = true;
    setSpec(undefined);
    fetch(url + (q ? `?${q}` : "")).then((r) => r.json()).then((d) => { if (live) { setSpec(d.spec ?? null); setReason(d.reason ?? ""); } })
      .catch((e) => { if (live) { setSpec(null); setReason(String(e)); } });
    return () => { live = false; };
  }, [url, q, ready]);
  return (
    <figure className="figure-card interactive">
      <div className="figure-head"><strong>{title}</strong><span className="spacer" />{controls}
        {spec && spec.type !== "message" && <ExplainButton onClick={() => explain({ title, caption, summary: summarizeChart(spec) })} />}</div>
      {spec ? <Fallback fallback={<p className="muted">This figure could not be drawn.</p>}><Chart spec={spec} name={name} source={url} /></Fallback>
        : spec === undefined ? <div className="figure-placeholder muted small"><span className="spinner" /> Loading…</div>
        : <p className="muted small" style={{ margin: "8px 0" }}>{wait || reason}</p>}
      {caption && <figcaption>{caption}</figcaption>}
    </figure>
  );
}

/** A small "type a gene" box for gene figures. */
export function GeneInput({ value, onChange, placeholder = "Gene, e.g. ISG15" }: { value: string; onChange: (g: string) => void; placeholder?: string }) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  return (
    <form className="gene-input" onSubmit={(e) => { e.preventDefault(); onChange(draft.trim()); }}>
      <input type="search" value={draft} onChange={(e) => setDraft(e.target.value)} placeholder={placeholder} aria-label="Gene" />
      <button type="submit" className="secondary small-btn" disabled={!draft.trim()}>Show</button>
    </form>
  );
}

/** "Explain" on a figure card: PoleStarAI explains the figure in plain words in the chat. */
export function ExplainButton({ onClick }: { onClick: () => void }) {
  return <button type="button" className="secondary small-btn explain-btn" onClick={onClick} title="PoleStarAI explains this figure in plain words">✦ Explain</button>;
}
