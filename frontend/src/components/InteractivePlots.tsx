import { useCallback, useEffect, useMemo, useState } from "react";
import { api, type DePoints, type PcaPoints, type Results, type UmapPoints } from "../api";
import Scatter, { groupColor, type ScatterGroup } from "./Scatter";

// Interactive versions of the code bank's main figures, drawn in the browser from the same result tables.
// The code bank's PNGs stay available for papers; these are for exploring.

const num = (v: number | null | undefined, d = 3) =>
  v === null || v === undefined || !Number.isFinite(v) ? "–" : Math.abs(v) > 0 && Math.abs(v) < 1e-3 ? v.toExponential(2) : v.toLocaleString(undefined, { maximumFractionDigits: d });
const css = (name: string, fb: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fb;

/** Which genes carry a label on a volcano plot: the 10 most significant to start with, then whatever the user adds. */
export function useGeneLabels(data: DePoints | null) {
  const defaults = useMemo(() => {
    if (!data) return new Set<number>();
    const idx = [...Array(data.n).keys()].filter((i) => data.direction[i] && data.padj[i] !== null);
    idx.sort((a, b) => (data.padj[a]! - data.padj[b]!) || Math.abs(data.log2fc[b]) - Math.abs(data.log2fc[a]));
    return new Set(idx.slice(0, 10));
  }, [data]);
  const [chosen, setChosen] = useState<{ data: DePoints | null; set: Set<number> } | null>(null);
  const labelled = chosen && chosen.data === data ? chosen.set : defaults;
  const set = useCallback((s: Set<number>) => setChosen({ data, set: s }), [data]);
  const toggle = useCallback((i: number) => {
    const s = new Set(labelled);
    if (s.has(i)) s.delete(i); else s.add(i);
    set(s);
  }, [labelled, set]);
  /** Label genes by name; returns the names not found. */
  const add = useCallback((names: string[]) => {
    if (!data) return names;
    const want = new Map(names.map((n) => [n.toLowerCase(), n]));
    const s = new Set(labelled), found = new Set<string>();
    for (let i = 0; i < data.n; i++) {
      for (const key of [data.label[i].toLowerCase(), data.gene_id[i].toLowerCase()]) {
        if (want.has(key)) { s.add(i); found.add(key); }
      }
    }
    set(s);
    return [...want].filter(([k]) => !found.has(k)).map(([, v]) => v);
  }, [data, labelled, set]);
  return { labelled, toggle, add, clear: () => set(new Set()), reset: () => set(defaults) };
}

export function Volcano({ data, testLevel, refLevel, labels, height = 460, fileName = "volcano" }: {
  data: DePoints; testLevel: string; refLevel: string; labels: ReturnType<typeof useGeneLabels>; height?: number; fileName?: string;
}) {
  const [mode, setMode] = useState<"volcano" | "ma">("volcano");
  const [search, setSearch] = useState("");
  const [missing, setMissing] = useState<string[]>([]);

  const { y, x, group, groups, capped, noPadj } = useMemo(() => {
    const n = data.n;
    const group = new Uint8Array(n);
    let up = 0, down = 0;
    for (let i = 0; i < n; i++) {
      const d = data.direction[i];
      group[i] = d === "up" ? 0 : d === "down" ? 1 : 2;
      if (d === "up") up++; else if (d === "down") down++;
    }
    const groups: ScatterGroup[] = [
      { name: `higher in ${testLevel}`, color: css("--up", "#d55e00"), count: up },
      { name: `lower in ${testLevel}`, color: css("--down", "#0072b2"), count: down },
      { name: "not significant", color: css("--chart-ns", "#9aa5b4"), count: n - up - down },
    ];
    let capped = 0, noPadj = 0;
    if (mode === "ma") {
      const x = data.base_mean.map((v) => (v !== null && v > 0 ? Math.log10(v) : NaN));
      return { x, y: data.log2fc, group, groups, capped, noPadj };
    }
    let max = 0;
    for (const p of data.padj) if (p !== null && p > 0) max = Math.max(max, -Math.log10(p));
    const cap = max > 0 ? max * 1.05 : 300;
    const y = data.padj.map((p) => {
      if (p === null) { noPadj++; return NaN; }
      if (p <= 0) { capped++; return cap; }
      return -Math.log10(p);
    });
    return { x: data.log2fc, y, group, groups, capped, noPadj };
  }, [data, mode, testLevel]);

  const onSearch = () => {
    const names = search.split(/[\s,;]+/).filter(Boolean);
    if (!names.length) return;
    setMissing(labels.add(names));
    setSearch("");
  };
  const lfc = data.log2fc_cutoff;
  const tooltip = (i: number) => (
    <>
      <strong>{data.label[i]}</strong>{data.gene_id[i] && data.gene_id[i] !== data.label[i] && <span className="muted"> {data.gene_id[i]}</span>}
      {data.name[i] && <div className="muted">{data.name[i]}</div>}
      <div>log2 fold change: <strong>{num(data.log2fc[i], 2)}</strong></div>
      <div>adjusted p-value: <strong>{data.padj[i] === 0 ? "< 1e-300" : num(data.padj[i])}</strong></div>
      <div>mean count: {num(data.base_mean[i], 0)}</div>
      <div className={data.direction[i] === "up" ? "up" : data.direction[i] === "down" ? "down" : "muted"}>
        {data.direction[i] === "up" ? `higher in ${testLevel}` : data.direction[i] === "down" ? `lower in ${testLevel}` : "not significant"}</div>
    </>
  );
  return (
    <div>
      <div className="row" style={{ flexWrap: "wrap", gap: 8, marginBottom: 6 }}>
        <div className="seg" role="group" aria-label="Plot type">
          <button type="button" className={mode === "volcano" ? "on" : ""} onClick={() => setMode("volcano")}>Volcano</button>
          <button type="button" className={mode === "ma" ? "on" : ""} onClick={() => setMode("ma")}>MA plot</button>
        </div>
        <input type="search" value={search} onChange={(e) => setSearch(e.target.value)} onKeyDown={(e) => e.key === "Enter" && onSearch()}
          placeholder="Label genes, e.g. ISG15 IFIT1" aria-label="Genes to label" style={{ maxWidth: 240 }} />
        <button type="button" className="secondary small-btn" onClick={onSearch} disabled={!search.trim()}>Label</button>
        <button type="button" className="secondary small-btn" onClick={labels.reset}>Top 10</button>
        <button type="button" className="secondary small-btn" onClick={labels.clear}>Clear labels</button>
        {missing.length > 0 && <span className="small" style={{ color: "var(--warn)" }}>Not in the tested genes: {missing.join(", ")}</span>}
      </div>
      <Scatter x={x} y={y} group={group} groups={groups} label={(i) => data.label[i]} tooltip={tooltip}
        labelled={labels.labelled} onPointClick={labels.toggle} height={height} fileName={`${fileName}_${mode}`}
        explainTitle={mode === "volcano" ? `Volcano plot: ${testLevel} vs ${refLevel}` : `MA plot: ${testLevel} vs ${refLevel}`}
        explainCaption={`Each point is a gene. Significant: adjusted p < ${data.padj_cutoff}${lfc > 0 ? ` and |log2 fold change| > ${lfc}` : ""}.`}
        xLabel={mode === "volcano" ? `log2 fold change (${testLevel} vs ${refLevel})` : "log10 mean count"}
        yLabel={mode === "volcano" ? "−log10 adjusted p-value" : `log2 fold change (${testLevel} vs ${refLevel})`}
        vLines={mode === "volcano" && lfc > 0 ? [-lfc, lfc] : undefined}
        hLines={mode === "volcano" ? [-Math.log10(data.padj_cutoff)] : lfc > 0 ? [-lfc, 0, lfc] : [0]}
        drawLast={(i) => group[i] !== 2}
        note={<>Dashed lines: the cut-offs (adjusted p &lt; {data.padj_cutoff}{lfc > 0 ? ` and |log2FC| > ${lfc}` : ""}).
          {mode === "volcano" && capped > 0 && ` ${capped} gene${capped > 1 ? "s" : ""} with p-value 0 (below the smallest number the computer stores) drawn at the top.`}
          {mode === "volcano" && noPadj > 0 && ` ${noPadj.toLocaleString()} genes without an adjusted p-value (filtered by DESeq2) are only on the MA plot.`}</>} />
    </div>
  );
}

export function PcaPlot({ data, defaultColour, height = 400 }: { data: PcaPoints; defaultColour?: string; height?: number }) {
  const pcs = Object.keys(data.pcs);
  const metaCols = Object.keys(data.metadata).filter((k) => new Set(data.metadata[k]).size < data.samples.length || data.samples.length <= 3);
  const [colour, setColour] = useState(defaultColour && data.metadata[defaultColour] ? defaultColour : metaCols[0] ?? "");
  const [ax, setAx] = useState<[string, string]>([pcs[0] ?? "PC1", pcs[1] ?? pcs[0] ?? "PC2"]);
  const [names, setNames] = useState(data.samples.length <= 24);
  const { groups, group } = useMemo(() => {
    const vals = data.metadata[colour] ?? data.samples.map(() => "all samples");
    const levels = [...new Set(vals)];
    return { groups: levels.map((l, i) => ({ name: l || "(blank)", color: groupColor(i), count: vals.filter((v) => v === l).length })),
      group: vals.map((v) => levels.indexOf(v)) };
  }, [data, colour]);
  const pct = (pc: string) => (data.percent_variance[pc] !== null && data.percent_variance[pc] !== undefined ? ` (${num(data.percent_variance[pc], 1)}% of variance)` : "");
  const labelled = useMemo(() => new Set(names ? data.samples.map((_, i) => i) : []), [names, data.samples]);
  const toNum = (v: (number | null)[]) => v.map((z) => (z === null ? NaN : z));
  return (
    <div>
      <div className="row" style={{ flexWrap: "wrap", gap: 8, marginBottom: 6 }}>
        <label className="small">Colour by{" "}
          <select value={colour} onChange={(e) => setColour(e.target.value)}>{Object.keys(data.metadata).map((k) => <option key={k}>{k}</option>)}</select></label>
        <label className="small">x <select value={ax[0]} onChange={(e) => setAx([e.target.value, ax[1]])}>{pcs.map((p) => <option key={p}>{p}</option>)}</select></label>
        <label className="small">y <select value={ax[1]} onChange={(e) => setAx([ax[0], e.target.value])}>{pcs.map((p) => <option key={p}>{p}</option>)}</select></label>
        <label className="small"><input type="checkbox" checked={names} onChange={(e) => setNames(e.target.checked)} /> sample names</label>
      </div>
      <Scatter x={toNum(data.pcs[ax[0]])} y={toNum(data.pcs[ax[1]])} group={group} groups={groups} radius={6} alpha={0.9}
        label={(i) => data.samples[i]} labelled={labelled} height={height} fileName={`pca_${ax[0]}_${ax[1]}`}
        explainTitle={`PCA of the samples, coloured by ${colour}`} explainCaption="Each point is a sample; samples with similar gene expression sit close together."
        xLabel={`${ax[0]}${pct(ax[0])}`} yLabel={`${ax[1]}${pct(ax[1])}`}
        tooltip={(i) => (<><strong>{data.samples[i]}</strong>
          {Object.entries(data.metadata).map(([k, v]) => <div key={k}><span className="muted">{k}:</span> {v[i]}</div>)}
          <div className="muted">{ax[0]} {num(data.pcs[ax[0]][i], 2)}, {ax[1]} {num(data.pcs[ax[1]][i], 2)}</div></>)} />
    </div>
  );
}

const UMAP_NAMES: Record<string, string> = { cell_type: "cell type", cluster: "cluster", group: "group", sample: "sample" };

export function UmapPlot({ data, height = 520, initial }: { data: UmapPoints; height?: number; initial?: string }) {
  const keys = Object.keys(data.colour_by);
  const [by, setBy] = useState(initial && data.colour_by[initial] ? initial : keys[0] ?? "cluster");
  const [names, setNames] = useState(true);
  const c = data.colour_by[by];
  const groups = useMemo(() => {
    const counts = new Array(c.levels.length).fill(0);
    for (const k of c.codes) counts[k]++;
    return c.levels.map((l, i) => ({ name: by === "cluster" ? `cluster ${l}` : l || "(none)", color: groupColor(i), count: counts[i] }));
  }, [c, by]);
  const radius = data.n_cells > 50000 ? 1 : data.n_cells > 10000 ? 1.4 : 2.2;
  return (
    <div>
      <div className="row" style={{ flexWrap: "wrap", gap: 8, marginBottom: 6 }}>
        <label className="small">Colour by{" "}
          <select value={by} onChange={(e) => setBy(e.target.value)}>{keys.map((k) => <option key={k} value={k}>{UMAP_NAMES[k] ?? k}</option>)}</select></label>
        <label className="small"><input type="checkbox" checked={names} onChange={(e) => setNames(e.target.checked)} /> names on the plot</label>
      </div>
      <Scatter x={data.x} y={data.y} group={c.codes} groups={groups} radius={radius} alpha={0.7} equalAspect
        groupLabels={names && c.levels.length <= 40} label={() => ""} height={height} fileName={`umap_by_${by}`}
        xLabel="UMAP 1" yLabel="UMAP 2"
        explainTitle={`UMAP of the cells, coloured by ${UMAP_NAMES[by] ?? by}`}
        explainCaption="Each point is a cell; cells with similar gene expression sit close together. The axes have no units."
        tooltip={(i) => (<>{keys.map((k) => <div key={k}><span className="muted">{UMAP_NAMES[k] ?? k}:</span> <strong>{data.colour_by[k].levels[data.colour_by[k].codes[i]]}</strong></div>)}</>)}
        note={data.n_total > data.n_cells ? `Showing a random ${data.n_cells.toLocaleString()} of ${data.n_total.toLocaleString()} cells.` : undefined} />
    </div>
  );
}

// Bulk RNA-seq: load the data for a run, then draw
export function InteractivePca({ jobId, colour, height }: { jobId: string; colour?: string; height?: number }) {
  const [data, setData] = useState<PcaPoints | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api.plotPca(jobId).then(setData).catch((e) => setErr((e as Error).message)); }, [jobId]);
  if (err) return <p className="muted small">Interactive PCA not available ({err}).</p>;
  if (!data) return <p className="muted"><span className="spinner" /> Loading…</p>;
  return <PcaPlot data={data} defaultColour={colour} height={height} />;
}

export function InteractiveVolcano({ jobId, r, height, labels: outer }: {
  jobId: string; r: Results; height?: number; labels?: ReturnType<typeof useGeneLabels>;
}) {
  const [data, setData] = useState<DePoints | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const own = useGeneLabels(data);
  useEffect(() => { api.plotDe(jobId).then(setData).catch((e) => setErr((e as Error).message)); }, [jobId]);
  if (err) return <p className="muted small">Interactive plot not available ({err}).</p>;
  if (!data) return <p className="muted"><span className="spinner" /> Loading the genes…</p>;
  return <Volcano data={data} labels={outer ?? own} height={height} testLevel={r.resolved_params.test_level}
    refLevel={r.resolved_params.reference_level} fileName={`volcano_${r.resolved_params.test_level}_vs_${r.resolved_params.reference_level}`} />;
}

