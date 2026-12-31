import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, scFileUrl, type DePoints, type Figure, type ScMessage, type ScMoreItem, type ScOverview, type UmapPoints } from "../api";
import { Badge, Markdown, Notice, Tabs } from "../components/common";
import { UmapPlot, useGeneLabels, Volcano } from "../components/InteractivePlots";
import { FigureCards, GeneInput, VizCard } from "../components/FigureCard";
import { useCopilot, type DockMessage } from "../components/Copilot";
import { useSort } from "../components/SortTable";
import { fmtTime } from "../format";

// One single-cell analysis: progress while it runs, then the results (overview, cell types, composition, differential
// expression per cell type, QC, methods and files) and a chat about them.

type Tab = "overview" | "types" | "composition" | "de" | "more" | "qc" | "files";
const RUNNING = new Set(["queued", "running"]);
const STEP_LABELS: Record<string, string> = {
  SC01_validate_scrna: "Check the inputs", SC02_cell_qc: "Cell quality control", SC03_doublets: "Doublets",
  SC04_normalise_integrate: "Normalise and integrate the samples", SC05_clusters: "Clusters and UMAP", SC06_markers: "Marker genes",
  SC07_cell_types: "Cell types", SC08_composition: "Cell-type composition", SC09_pseudobulk_de: "Differential expression per cell type",
  SC10_scrna_report: "Methods text",
};
// R writes a one-item list as a plain value in JSON: read lists from the results with this
const asList = (x: unknown): string[] => (x === undefined || x === null ? [] : Array.isArray(x) ? x.map(String) : [String(x)]);
const fmt = (x: string | number | undefined | null, d = 2) => {
  const n = Number(x);
  if (x === undefined || x === null || x === "" || Number.isNaN(n)) return "–";
  return Math.abs(n) > 0 && Math.abs(n) < 1e-3 ? n.toExponential(1) : n.toLocaleString(undefined, { maximumFractionDigits: d });
};

export default function ScRun() {
  const { jobId = "" } = useParams();
  const [ov, setOv] = useState<ScOverview | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("overview");
  const [refs, setRefs] = useState<Record<string, string>>({});
  useEffect(() => { api.sc.status().then((s) => setRefs(s.references)).catch(() => undefined); }, []);

  useEffect(() => {
    let live = true, timer = 0;
    const poll = async () => {
      try {
        const o = await api.sc.job(jobId);
        if (!live) return;
        setOv(o);
        if (RUNNING.has(o.status)) timer = window.setTimeout(poll, 3000);
      } catch (e) { if (live) setErr((e as Error).message); }
    };
    poll();
    return () => { live = false; window.clearTimeout(timer); };
  }, [jobId]);

  if (err) return <Notice kind="fail">{err}</Notice>;
  if (!ov) return <p className="muted"><span className="spinner" /> Loading…</p>;
  const done = ov.status === "success" || ov.status === "success_with_errors";
  const pb = ov.pseudobulk;
  const nDe = Object.values(pb?.cell_types ?? {}).reduce((a, c) => a + c.n_significant, 0);

  return (
    <>
      <p className="small"><Link to="/sc">← Single-cell RNA-seq</Link></p>
      <div className="row" style={{ flexWrap: "wrap" }}>
        <h1 style={{ margin: 0 }}>{ov.title}</h1><Badge status={ov.status} />
        <span className="spacer" />
        {done && <a className="button secondary" href={`/api/sc/jobs/${jobId}/download`}>Download results (.zip)</a>}
      </div>
      <p className="muted small">{ov.samples.length} samples · started {fmtTime(ov.created)}{ov.finished ? ` · finished ${fmtTime(ov.finished)}` : ""}
        {" "}· cell types: {refs[String(ov.config.annotation_reference)] ?? String(ov.config.annotation_reference)}{(ov.config.covariates as string[] | undefined)?.length ? " · paired by donor" : ""}</p>

      <ScCopilot ov={ov} done={done} />
      {!done && <Progress ov={ov} onCancel={async () => setOv({ ...ov, ...(await api.sc.cancel(jobId)) })} />}

      {done && (
        <>
          {ov.status === "success_with_errors" && <Notice kind="warning">Some optional steps did not finish; see Methods &amp; files.</Notice>}
          <div className="tiles">
            <div className="tile"><div className="value">{fmt(ov.summary?.cells?.final ?? ov.summary?.cells?.after_qc, 0)}</div><div className="label">cells analysed (of {fmt(ov.summary?.cells?.input, 0)})</div></div>
            <div className="tile"><div className="value">{fmt(ov.summary?.n_clusters, 0)}</div><div className="label">clusters</div></div>
            <div className="tile"><div className="value">{Object.keys(ov.summary?.cell_types ?? {}).length}</div><div className="label">cell types</div></div>
            <div className="tile"><div className="value">{pb?.tested ? nDe.toLocaleString() : "–"}</div><div className="label">significant genes (all cell types)</div></div>
          </div>
          <Tabs<Tab> active={tab} onChange={setTab} tabs={[
            { id: "overview", label: "Overview" }, { id: "types", label: "Cell types" }, { id: "composition", label: "Composition" },
            { id: "de", label: "Genes per cell type" },
            ...(ov.more && Object.keys(ov.more).length ? [{ id: "more" as Tab, label: "More analyses" }] : []),
            { id: "qc", label: "Quality" }, { id: "files", label: "Methods & files" }]} />
          {tab === "overview" && <Overview ov={ov} />}
          {tab === "types" && <CellTypes ov={ov} />}
          {tab === "composition" && <Composition ov={ov} />}
          {tab === "de" && <De ov={ov} />}
          {tab === "more" && <More ov={ov} />}
          {tab === "qc" && <Quality ov={ov} />}
          {tab === "files" && <Files ov={ov} />}
        </>
      )}
    </>
  );
}

function Progress({ ov, onCancel }: { ov: ScOverview; onCancel: () => void }) {
  const icon = (s: string) => s === "success" ? "✓" : s === "running" ? <span className="spinner" /> : s === "failed" ? "✗" : "·";
  return (
    <section className="card">
      {ov.error && <Notice kind="fail">{ov.error}</Notice>}
      {RUNNING.has(ov.status) && (
        <div className="row"><strong>{ov.progress}%</strong><span className="muted small">The page updates by itself. Large datasets take tens of minutes.</span>
          <span className="spacer" /><button className="secondary" onClick={onCancel}>Cancel</button></div>
      )}
      <ul className="progress-list">
        {ov.steps.map((s) => (
          <li key={s.name}><span style={{ width: 20 }}>{icon(s.status)}</span>
            <div><strong>{STEP_LABELS[s.name] ?? s.name}</strong>{s.seconds !== null && <span className="muted small"> · {fmt(s.seconds, 0)} s</span>}
              <div className="muted small">{s.description}</div></div></li>))}
      </ul>
      {ov.log_tail.length > 0 && <details className="small"><summary className="muted">Log</summary><pre className="log">{ov.log_tail.join("\n")}</pre></details>}
    </section>
  );
}

function FigureGrid({ jobId, figures }: { jobId: string; figures: Figure[] }) {
  return <FigureCards items={figures.map((f) => ({ key: f.path, title: f.title, caption: f.caption,
    png: scFileUrl(jobId, f.path), download: scFileUrl(jobId, f.path, true) }))} />;
}

const isUmap = (f: Figure) => /\/umap_[a-z_]+\.png$/.test(f.path);
function UmapPngLinks({ ov }: { ov: ScOverview }) {
  const u = (ov.figures ?? []).filter(isUmap);
  if (!u.length) return null;
  return <p className="muted small">The code bank's UMAP figures (PNG): {u.map((f, i) => <span key={f.path}>{i > 0 && " · "}<a href={scFileUrl(ov.id, f.path, true)}>{f.title}</a></span>)}</p>;
}

const figs = (ov: ScOverview, ...paths: string[]) => (ov.figures ?? []).filter((f) => paths.some((p) => f.path.startsWith(p)));

function Overview({ ov }: { ov: ScOverview }) {
  const warnings = asList(ov.summary?.warnings);
  return (
    <>
      <section className="card">
        {(ov.headline ?? []).map((h, i) => <Markdown key={i} text={h} />)}
        {warnings.length > 0 && (
          <details className="small"><summary className="muted">{warnings.length} note{warnings.length > 1 ? "s" : ""} from the code bank's checks</summary>
            <ul>{warnings.map((w) => <li key={w}>{w}</li>)}</ul></details>
        )}
      </section>
      <InteractiveUmap jobId={ov.id} ov={ov} />
      <GeneExplorer ov={ov} />
      <FigureGrid jobId={ov.id} figures={figs(ov, "SC09_pseudobulk_de/de_genes", "SC08_composition")} />
    </>
  );
}

// Pick a gene: where it is expressed on the UMAP, and how much in each cell type and group
function GeneExplorer({ ov }: { ov: ScOverview }) {
  const cts = ov.pseudobulk?.cell_types ?? {};
  const top = Object.entries(cts).sort((a, b) => b[1].n_significant - a[1].n_significant)[0];
  const first = top ? asList(top[1].top_up)[0] ?? "" : "";
  const [gene, setGene] = useState("");
  const g = gene || first;
  const base = `/api/sc/jobs/${ov.id}/viz`;
  return (
    <section className="card">
      <div className="row"><h2 style={{ margin: 0 }}>Gene explorer</h2><span className="spacer" />
        <GeneInput value={g} onChange={setGene} placeholder="Gene, e.g. ISG15" /></div>
      <p className="muted small" style={{ margin: "6px 0 0" }}>Type any gene to see which cells express it, and how much in each cell type and group.</p>
      <div className="figure-cards">
        <VizCard name="gene_umap" url={`${base}/gene_umap`} params={{ gene: g }} wait={g ? undefined : "Type a gene."} title={`${g || "Gene"} on the UMAP`} />
        <VizCard name="gene_violin" url={`${base}/gene_violin`} params={{ gene: g }} wait={g ? undefined : "Type a gene."} title={`${g || "Gene"} per cell type and group`} />
      </div>
    </section>
  );
}

function InteractiveUmap({ jobId, ov, initial }: { jobId: string; ov: ScOverview; initial?: string }) {
  const [data, setData] = useState<UmapPoints | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api.sc.plotUmap(jobId).then(setData).catch((e) => setErr((e as Error).message)); }, [jobId]);
  return (
    <section className="card">
      <h2>UMAP</h2>
      {err && <Notice kind="warning">The interactive UMAP could not be loaded ({err}); the code bank's figures are under Cell types.</Notice>}
      {!data && !err && <p className="muted"><span className="spinner" /> Loading the cells…</p>}
      {data && <UmapPlot data={data} initial={initial} />}
      <UmapPngLinks ov={ov} />
    </section>
  );
}

function CellTypes({ ov }: { ov: ScOverview }) {
  const top = ov.markers?.top_markers ?? {};
  const t = useSort(ov.cell_types_per_cluster ?? []);
  return (
    <>
      <section className="card">
        <p className="muted small" style={{ marginTop: 0 }}>Cell types come from the code bank (SingleR against {String(ov.cell_types?.reference ?? "the reference")}): each
          cluster takes the label most of its cells have; below {Math.round(100 * Number(ov.cell_types?.min_fraction ?? 0.5))}% it is "mixed". The marker genes
          let you check a label; if one looks wrong, rerun with another reference rather than relabelling by hand.</p>
        <div className="table-wrap">
          <table>
            <thead><tr>{t.th("cluster", "Cluster", { firstDir: "asc" })}{t.th("cell_type", "Cell type")}{t.th("n_cells", "Cells", { num: true })}
              {t.th("fraction", "Cells with this label", { num: true })}{t.th("second", "Next label")}<th>Top markers</th></tr></thead>
            <tbody>{t.sorted.map((r) => (
              <tr key={r.cluster}><td>{r.cluster}</td><td><strong>{r.cell_type}</strong></td><td className="num">{fmt(r.n_cells, 0)}</td>
                <td className="num">{r.fraction ? `${Math.round(100 * Number(r.fraction))}%` : "–"}</td><td className="muted">{r.second || ""}</td>
                <td className="small">{asList(top[r.cluster]).join(", ")}</td></tr>))}
            </tbody>
          </table>
        </div>
      </section>
      <InteractiveUmap jobId={ov.id} ov={ov} initial="cluster" />
      <FigureGrid jobId={ov.id} figures={figs(ov, "SC07", "SC05", "SC06").filter((f) => !isUmap(f))} />
    </>
  );
}

function Composition({ ov }: { ov: ScOverview }) {
  const c = ov.composition;
  const rows = ov.composition_test ?? [];
  const cols = rows.length ? Object.keys(rows[0]).filter((k) => k.startsWith("mean_proportion_")) : [];
  const t = useSort(rows);
  return (
    <>
      <section className="card">
        <p className="muted small" style={{ marginTop: 0 }}>{c?.tested ? `${c.method}. Samples are the replicates.` : c?.reason}</p>
        {rows.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead><tr>{t.th("cell_type", "Cell type")}{cols.map((k) => t.th(k, k.replace("mean_proportion_", ""), { num: true }))}
                {t.th("ratio_test_vs_reference", "Ratio", { num: true })}{t.th("fdr", "FDR", { num: true, firstDir: "asc" })}{t.th("direction", "Change")}</tr></thead>
              <tbody>{t.sorted.map((r) => (
                <tr key={r.cell_type}><td>{r.cell_type}</td>{cols.map((k) => <td key={k} className="num">{(100 * Number(r[k])).toFixed(1)}%</td>)}
                  <td className="num">{fmt(r.ratio_test_vs_reference)}</td><td className="num">{fmt(r.fdr, 3)}</td>
                  <td className={r.direction === "more in test" ? "up" : r.direction === "less in test" ? "down" : "muted"}>{r.direction}</td></tr>))}
              </tbody>
            </table>
          </div>
        )}
        <p className="muted small">Proportions add up to 100%: when one cell type expands, the others' shares fall even if their numbers do not.</p>
      </section>
      <div className="figure-cards">
        <VizCard name="proportions_box" url={`/api/sc/jobs/${ov.id}/viz/proportions_box`} title="Cell-type shares per sample, by group" />
      </div>
      <FigureGrid jobId={ov.id} figures={figs(ov, "SC08")} />
    </>
  );
}

type DeRow = { i: number; gene: string; log2fc: number; padj: number | null; base_mean: number | null; direction: string };
const PAGE = 100;

function De({ ov }: { ov: ScOverview }) {
  const pb = ov.pseudobulk;
  const types = Object.keys(pb?.cell_types ?? {});
  const [ct, setCt] = useState(types[0] ?? "");
  const [q, setQ] = useState("");
  const [sig, setSig] = useState(true);
  const [page, setPage] = useState(1);
  const [data, setData] = useState<DePoints | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const labels = useGeneLabels(data);
  useEffect(() => {
    if (!ct || !pb?.tested) return;
    setData(null); setErr(null);
    api.sc.plotDe(ov.id, ct).then(setData).catch((e) => setErr((e as Error).message));
  }, [ov.id, ct, pb?.tested]);
  const rows = useMemo<DeRow[]>(() => {
    if (!data) return [];
    const terms = q.toLowerCase().split(/[\s,;]+/).filter(Boolean);
    const out: DeRow[] = [];
    for (let i = 0; i < data.n; i++) {
      if (sig && !terms.length && !data.direction[i]) continue;
      if (terms.length && !terms.some((t) => data.label[i].toLowerCase().includes(t))) continue;
      out.push({ i, gene: data.label[i], log2fc: data.log2fc[i], padj: data.padj[i], base_mean: data.base_mean[i], direction: data.direction[i] || "not significant" });
    }
    return out;
  }, [data, q, sig]);
  const t = useSort(rows, undefined, { key: "padj", dir: "asc" });
  useEffect(() => setPage(1), [ct, q, sig, t.sort]);
  if (!pb?.tested) return <Notice kind="info">{pb?.reason ?? "Differential expression was not run."}</Notice>;
  const info = pb.cell_types?.[ct];
  const cfg = ov.config as Record<string, unknown>;
  const pages = Math.max(1, Math.ceil(t.sorted.length / PAGE));
  const shown = t.sorted.slice((page - 1) * PAGE, page * PAGE);
  return (
    <>
      <section className="card">
        <p className="muted small" style={{ marginTop: 0 }}>Pseudobulk: each sample's counts are summed per cell type and compared with the main pipeline's DESeq2
          ({pb.significance_rule}; {pb.sign_convention}).</p>
        <div className="row" style={{ flexWrap: "wrap", gap: 10 }}>
          <label className="field"><span>Cell type</span>
            <select value={ct} onChange={(e) => setCt(e.target.value)}>{types.map((t) => <option key={t} value={t}>{t} ({pb.cell_types![t].n_up}↑ {pb.cell_types![t].n_down}↓)</option>)}</select></label>
        </div>
        {info && <p className="small muted">{fmt(info.n_cells, 0)} cells; samples: {Object.entries(info.samples).map(([g, n]) => `${g} ${n}`).join(", ")};
          {" "}{fmt(info.n_genes_tested, 0)} genes tested{asList(info.covariates_used).length ? `; design with ${asList(info.covariates_used).join(", ")}` : ""}.</p>}
        {err && <Notice kind="fail">{err}</Notice>}
        {!data && !err && <p className="muted"><span className="spinner" /> Loading {ct}…</p>}
        {data && <Volcano data={data} labels={labels} testLevel={String(cfg.test_level ?? "test")} refLevel={String(cfg.reference_level ?? "reference")}
          fileName={`volcano_${ct.replace(/[^A-Za-z0-9]+/g, "_")}`} />}
      </section>
      {data && (
        <section className="card">
          <h2>Gene table: {ct}</h2>
          <div className="row" style={{ flexWrap: "wrap", gap: 10 }}>
            <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Find genes, e.g. ISG15 IFIT1" aria-label="Find genes" style={{ maxWidth: 280 }} />
            <label className="small"><input type="checkbox" checked={sig} disabled={!!q.trim()} onChange={(e) => setSig(e.target.checked)} /> significant only</label>
            <span className="muted small">{t.sorted.length.toLocaleString()} genes · click a column to sort, a row to label the gene on the plot</span>
          </div>
          <div className="table-wrap" style={{ maxHeight: 520 }}>
            <table>
              <thead><tr>{t.th("gene", "Gene")}{t.th("log2fc", "log2 FC", { num: true })}{t.th("padj", "padj", { num: true, firstDir: "asc" })}
                {t.th("base_mean", "Mean count", { num: true })}{t.th("direction", "Direction")}</tr></thead>
              <tbody>{shown.map((r) => (
                <tr key={r.i} className={`clickable${labels.labelled.has(r.i) ? " picked" : ""}`} onClick={() => labels.toggle(r.i)}>
                  <td>{r.gene}</td><td className={`num ${r.log2fc > 0 ? "up" : "down"}`}>{fmt(r.log2fc)}</td>
                  <td className="num">{r.padj === 0 ? "< 1e-300" : fmt(r.padj, 3)}</td><td className="num">{fmt(r.base_mean, 0)}</td>
                  <td className={r.direction === "up" ? "up" : r.direction === "down" ? "down" : "muted"}>{r.direction}</td></tr>))}
              </tbody>
            </table>
            {t.sorted.length === 0 && <p className="muted small">No genes{sig && !q ? " significant" : ""}{q ? ` matching "${q}"` : ""}.</p>}
          </div>
          {pages > 1 && (
            <div className="row" style={{ marginTop: 8 }}>
              <button className="secondary small-btn" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button>
              <span className="muted small">Page {page} of {pages}</span>
              <button className="secondary small-btn" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</button>
            </div>)}
          {pb.not_tested && Object.keys(pb.not_tested).length > 0 && (
            <p className="muted small">Not tested: {Object.entries(pb.not_tested).map(([k, v]) => `${k} (${v})`).join("; ")}.</p>)}
        </section>
      )}
      <div className="figure-cards one">
        <VizCard name="volcano_grid" url={`/api/sc/jobs/${ov.id}/viz/volcano_grid`} title="Volcano plots of every cell type" />
      </div>
      <div className="figure-cards">
        <VizCard name="pseudobulk_pca" url={`/api/sc/jobs/${ov.id}/viz/pseudobulk_pca`} title="Samples per cell type (pseudobulk PCA)" />
      </div>
      <FigureGrid jobId={ov.id} figures={figs(ov, "SC09")} />
    </>
  );
}

function Quality({ ov }: { ov: ScOverview }) {
  const rows = ov.qc_per_sample ?? [];
  const t = useSort(rows);
  return (
    <>
      <section className="card">
        <p className="muted small" style={{ marginTop: 0 }}>{ov.qc?.rule}.</p>
        {(Array.isArray(ov.qc?.flags) ? ov.qc!.flags : []).map((f) => <Notice key={f.sample_id + f.flag} kind="warning">{f.message}</Notice>)}
        <div className="table-wrap">
          <table>
            <thead><tr>{t.th("sample_id", "Sample")}{t.th("cells_before", "Cells before", { num: true })}{t.th("cells_after", "After QC", { num: true })}
              {t.th("removed_fraction", "Removed", { num: true })}{t.th("median_counts", "Median UMIs", { num: true })}
              {t.th("median_genes", "Median genes", { num: true })}{t.th("median_mito_pct", "Median % mito", { num: true })}</tr></thead>
            <tbody>{t.sorted.map((r) => (
              <tr key={r.sample_id}><td>{r.sample_id}</td><td className="num">{fmt(r.cells_before, 0)}</td><td className="num">{fmt(r.cells_after, 0)}</td>
                <td className="num">{(100 * Number(r.removed_fraction)).toFixed(1)}%</td><td className="num">{fmt(r.median_counts, 0)}</td>
                <td className="num">{fmt(r.median_genes, 0)}</td><td className="num">{fmt(r.median_mito_pct, 1)}</td></tr>))}
            </tbody>
          </table>
        </div>
        {ov.doublets && <p className="small">Doublets: {fmt(ov.doublets.n_doublets, 0)} ({(100 * Number(ov.doublets.doublet_rate ?? 0)).toFixed(1)}%), {ov.doublets.method}{ov.doublets.removed ? ", removed" : ""}.</p>}
      </section>
      <FigureGrid jobId={ov.id} figures={figs(ov, "SC02", "SC03", "SC04")} />
    </>
  );
}

function Files({ ov }: { ov: ScOverview }) {
  return (
    <>
      <section className="card">
        <h2>Downloads</h2>
        <ul>
          {(ov.tables ?? []).map((t) => <li key={t.path}><a href={scFileUrl(ov.id, t.path, true)}>{t.label}</a> <span className="muted small">{t.path}</span></li>)}
          <li><a href={`/api/sc/jobs/${ov.id}/download`}>Everything (.zip)</a> <span className="muted small">all tables, figures, logs and provenance</span></li>
          <li><a href={`/api/sc/jobs/${ov.id}/object`}>The Seurat object (.rds)</a> <span className="muted small">raw counts, normalised data, clusters, UMAP and cell types, for your own work in R</span></li>
        </ul>
      </section>
      {ov.methods_md && <section className="card"><Markdown text={ov.methods_md} /></section>}
      {ov.validation && (
        <section className="card"><h2>Input check</h2>
          <ul className="check-list">{(Array.isArray(ov.validation.checks) ? ov.validation.checks : []).map((c) => <li key={c.id + c.message}><Badge status={c.status} /><span>{c.message}</span></li>)}</ul>
        </section>)}
    </>
  );
}

// The chat about these results lives in the panel on the right (either model)
function ScCopilot({ ov, done }: { ov: ScOverview; done: boolean }) {
  const [t, setT] = useState<ScMessage[]>([]);
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (done) api.sc.chat(ov.id).then((r) => setT(r.transcript)).catch(() => undefined); }, [ov.id, done]);
  const cfg = ov.config as Record<string, unknown>;
  const test = String(cfg.test_level ?? "the test group");
  const types = Object.keys(ov.pseudobulk?.cell_types ?? {});
  useCopilot({
    key: `sc:${ov.id}`, title: `About this analysis: ${ov.title}`,
    examples: [`Which cell types respond most in ${test}?`, `Is ISG15 up in ${types[1] ?? types[0] ?? "B cells"}?`,
      "How many cells passed quality control in each sample?"],
    messages: t.map((m): DockMessage => ({ role: m.role, text: m.text, files: m.files, model: m.model })),
    busy, busyText: "Reading the results…",
    disabled: done ? undefined : "The chat opens when the analysis has finished.",
    send: async (text, model) => {
      setT((cur) => [...cur, { role: "user", text }]); setBusy(true);
      try { setT((await api.sc.ask(ov.id, text, model)).transcript); }
      catch (e) { setT((cur) => [...cur, { role: "guardrail", text: (e as Error).message }]); }
      finally { setBusy(false); }
    },
    reset: async () => setT((await api.sc.resetChat(ov.id)).transcript),
  });
  return null;
}

// Code bank v0.11.0: RNA velocity, cell-cell communication, splicing, poly(A) sites, integration with other omics.
// Each section says what the step found, or why it did not run (e.g. velocity needs the raw reads).
const MORE: { key: "velocity" | "communication" | "splicing" | "polya_sites"; title: string; prefix: string; what: string }[] = [
  { key: "velocity", title: "RNA velocity", prefix: "SC11", what: "Where cells are heading, from their spliced and unspliced RNA (scVelo). It describes the cells; it does not compare the groups." },
  { key: "communication", title: "Cell-cell communication", prefix: "SC12", what: "Which cell types may signal to which, through which ligand -> receptor pairs, and what changes between the groups (LIANA; samples are the replicates). Predictions from expression, to test experimentally." },
  { key: "splicing", title: "Splicing per cell type", prefix: "SC13", what: "Changes in splice-junction use within each cell type (pseudobulk, edgeR)." },
  { key: "polya_sites", title: "Poly(A) sites", prefix: "SC14", what: "Changes in which poly(A) site each gene uses, per cell type: shorter or longer 3' ends." },
]

function MoreSection({ ov, title, what, item, prefix }: { ov: ScOverview; title: string; what: string; item?: ScMoreItem; prefix: string }) {
  if (!item) return null
  const figures = (ov.figures ?? []).filter((f) => f.path.startsWith(prefix))
  const tables = (ov.tables ?? []).filter((t) => t.path.startsWith(prefix))
  return (
    <section className="card">
      <h2 style={{ marginTop: 0 }}>{title} {item.ran ? <Badge status="success" label="ran" /> : <Badge status="warning" label="not run" />}</h2>
      <p className="muted small" style={{ marginTop: 0 }}>{what}</p>
      {!item.ran && <p>{item.why}</p>}
      {item.ran && <>
        {item.per_cell_type && <ul className="small">{Object.entries(item.per_cell_type).map(([k, v]) => <li key={k}><strong>{k}</strong>: {String(v)}</li>)}</ul>}
        {typeof item.tested === "number" && <p className="small">{String(item.tested)} interactions tested; {String(item.significant)} significant ({String(item.up)} stronger, {String(item.down)} weaker in the compared group).</p>}
        {typeof item.median_fit_r === "number" && <p className="small">{String(item.bulk_samples)} bulk samples; median fit r = {String(item.median_fit_r)} (1 = the cell types explain the bulk profile fully).</p>}
        {Array.isArray(item.group_test) && item.group_test.length > 0 && <ul className="small">{(item.group_test as string[]).map((g) => <li key={g}>{g}</li>)}</ul>}
        {Array.isArray(item.layers) && <p className="small">Layers: {(item.layers as string[]).join(", ")}.</p>}
        {item.factor_most_related_to_groups != null && (() => { const f = item.factor_most_related_to_groups as { factor: string; r: number; p: number };
          return <p className="small"><strong>{f.factor}</strong> relates most to the groups (r = {Number(f.r).toFixed(2)}, p = {Number(f.p).toPrecision(2)}).</p> })()}
        {!!item.top?.length && <><p className="small" style={{ marginBottom: 2 }}><strong>Top results</strong></p><ul className="small">{item.top.map((t) => <li key={t}>{t}</li>)}</ul></>}
        {!!item.flags?.length && item.flags.map((f) => <Notice key={f} kind="warning">{f}</Notice>)}
        {(item.limits || item.note) && <p className="muted small">{item.limits || item.note}</p>}
        <FigureGrid jobId={ov.id} figures={figures} />
        {tables.length > 0 && <p className="small">Tables: {tables.map((t, i) => <span key={t.path}>{i > 0 && " · "}<a href={scFileUrl(ov.id, t.path, true)}>{t.label}</a></span>)}</p>}
      </>}
    </section>
  )
}

function More({ ov }: { ov: ScOverview }) {
  const m = ov.more ?? {}
  const ig = m.integration
  return (
    <>
      {MORE.map((x) => <MoreSection key={x.key} ov={ov} title={x.title} what={x.what} item={m[x.key]} prefix={x.prefix} />)}
      {ig && <>
        <MoreSection ov={{ ...ov, figures: (ov.figures ?? []).filter((f) => f.path.includes("deconvolution")), tables: (ov.tables ?? []).filter((t) => t.path.includes("deconvolution")) }}
          title="Bulk RNA-seq deconvolution" prefix="SC15" item={ig.bulk_deconvolution}
          what="Each bulk RNA-seq sample as a mix of this study's cell types: estimated cell-type shares, and their difference between the bulk groups." />
        <MoreSection ov={{ ...ov, figures: (ov.figures ?? []).filter((f) => f.path.includes("mofa")), tables: (ov.tables ?? []).filter((t) => t.path.includes("mofa")) }}
          title="Multi-omics factors (MOFA2)" prefix="SC15" item={ig.mofa}
          what="Factors shared across the cell types' expression, the cell-type composition and any other omics of the same samples; which layers each factor explains and how it relates to the groups. Exploratory with few samples." />
      </>}
    </>
  )
}

