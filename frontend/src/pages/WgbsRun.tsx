import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, wgbsFileUrl, type ScMessage, type WgbsOverview } from "../api";
import { useCopilot, useExplainFigure, useOpenCopilot, type DockMessage } from "../components/Copilot";
import { ExplainButton, VizCard } from "../components/FigureCard";
import { useSort } from "../components/SortTable";
import { Badge, Markdown, Notice, Tabs } from "../components/common";
import { fmtTime } from "../format";

// One WGBS analysis: progress while it runs, then methylation levels per sample and context, line plots across genes,
// the differentially methylated regions and genes, sample quality, the report and the downloads, with the results chat.

type Tab = "overview" | "levels" | "profiles" | "regions" | "quality" | "report" | "files";
type Row = Record<string, string | number | boolean | null>;
const pct = (v: unknown, d = 1) => (typeof v === "number" ? `${(100 * v).toFixed(d)}%` : "–");

export default function WgbsRun() {
  const { jobId = "" } = useParams();
  const [ov, setOv] = useState<WgbsOverview | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("overview");

  useEffect(() => {
    let live = true;
    let t: number | undefined;
    const load = () => api.wgbs.job(jobId).then((o) => {
      if (!live) return;
      setOv(o);
      if (!["success", "success_with_errors", "failed", "cancelled", "interrupted"].includes(o.job.status)) t = window.setTimeout(load, 4000);
    }).catch((e) => setErr((e as Error).message));
    load();
    return () => { live = false; window.clearTimeout(t); };
  }, [jobId]);

  if (err) return <Notice kind="fail">{err}</Notice>;
  if (!ov) return <p><span className="spinner" /> Loading…</p>;
  const job = ov.job;
  const diff = (ov.summaries?.differential ?? {}) as { ran?: boolean };
  return (
    <>
      <p className="small"><Link to="/wgbs">← DNA methylation</Link></p>
      <div className="row" style={{ flexWrap: "wrap" }}>
        <h1 style={{ margin: 0 }}>{job.title}</h1><Badge status={job.status} />
        <span className="spacer" />
        {ov.done && <a className="button secondary" href={`/api/wgbs/jobs/${jobId}/download`}>Download results (.zip)</a>}
      </div>
      <p className="muted small">{job.n_samples} samples ({Object.entries(job.groups ?? {}).map(([g, n]) => `${n} ${g}`).join(", ")})
        {job.case ? ` · ${job.case} vs ${job.control}` : ""} · {job.input_kind === "fastq" ? "from reads" : "from methylation calls"}
        {job.genome ? ` · genome ${job.genome}` : ""} · started {fmtTime(job.created)}{job.finished ? ` · finished ${fmtTime(job.finished)}` : ""}</p>
      <WgbsCopilot ov={ov} />
      {!ov.done && <Progress ov={ov} onCancel={async () => { await api.wgbs.cancel(jobId); setOv(await api.wgbs.job(jobId)); }} />}
      {ov.done && (
        <>
          <Tabs<Tab> active={tab} onChange={setTab} tabs={[
            { id: "overview", label: "Overview" }, { id: "levels", label: "Methylation levels" }, { id: "profiles", label: "Line plots across genes" },
            ...(diff.ran ? [{ id: "regions" as Tab, label: "Regions & genes" }] : []), { id: "quality", label: "Quality" },
            { id: "report", label: "Report & methods" }, { id: "files", label: "Downloads" }]} />
          {tab === "overview" && <Overview ov={ov} go={setTab} />}
          {tab === "levels" && <Levels jobId={jobId} ov={ov} />}
          {tab === "profiles" && <Profiles jobId={jobId} ov={ov} />}
          {tab === "regions" && <Regions jobId={jobId} ov={ov} />}
          {tab === "quality" && <Quality jobId={jobId} ov={ov} />}
          {tab === "report" && <Report ov={ov} />}
          {tab === "files" && <Files jobId={jobId} ov={ov} />}
        </>
      )}
    </>
  );
}

function Progress({ ov, onCancel }: { ov: WgbsOverview; onCancel: () => void }) {
  const running = ["queued", "running"].includes(ov.job.status);
  const icon = (s: string) => s === "done" ? "✓" : s === "running" ? <span className="spinner" /> : s === "failed" ? "✗" : s === "skipped" ? "–" : "·";
  const todo = ov.progress.filter((p) => p.status !== "skipped");
  const done = todo.filter((p) => p.status === "done").length;
  return (
    <section className="card">
      {ov.job.error && <Notice kind="fail">{ov.job.error}</Notice>}
      {running && (
        <div className="row"><strong>{Math.round((done / Math.max(todo.length, 1)) * 100)}%</strong>
          <span className="muted small">The page updates by itself. {ov.job.input_kind === "fastq"
            ? "Aligning whole-genome reads takes hours per sample."
            : "Reading the call files takes a few minutes per sample for a whole genome; then the comparison 10-30 minutes. The example takes about 10 minutes."}</span>
          <span className="spacer" /><button className="secondary" onClick={onCancel}>Cancel</button></div>)}
      <ul className="progress-list">
        {ov.progress.map((s) => (
          <li key={s.name} className={s.status === "skipped" ? "muted" : undefined}><span style={{ width: 20 }}>{icon(s.status)}</span>
            <div><strong>{s.text}</strong>{s.status === "skipped" ? <span className="muted small"> · not needed (methylation calls given)</span> : null}
              {s.seconds ? <span className="muted small"> · {s.seconds >= 120 ? `${Math.round(s.seconds / 60)} min` : `${Math.round(s.seconds)} s`}</span> : null}</div></li>))}
      </ul>
    </section>
  );
}

function Overview({ ov, go }: { ov: WgbsOverview; go: (t: Tab) => void }) {
  const openChat = useOpenCopilot();
  const lv = (ov.summaries?.levels ?? {}) as { group_means?: Record<string, Record<string, number>>; shown?: string[] };
  const diff = (ov.summaries?.differential ?? {}) as { ran?: boolean; reason?: string; top_dmrs?: { region: string; difference: number; gene?: string }[];
    top_genes_ch?: { gene: string; difference: number; fdr: number }[]; gene_ch_context?: string; case?: string };
  const warn = ov.run_summary?.warnings ?? [];
  const shown = lv.shown ?? ["mCG", "mCA"];
  return (
    <>
      <section className="card">
        <h2>In short</h2>
        <ul>{(ov.headline ?? []).map((h) => <li key={h}>{h}</li>)}</ul>
        <p className="muted small">Levels are methylated reads over all reads at the cytosines of a context. mCG (C followed by G) is most DNA methylation;
          mCA and the other non-CpG contexts are a few percent in neurons and much lower in most other cells. A difference in methylation is not
          by itself a difference in gene expression.</p>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          <button type="button" className="secondary" onClick={() => openChat("Summarise the findings in plain words.")}>Ask PoleStarAI to summarise</button>
        </div>
        {warn.length > 0 && (
          <details className="small" style={{ marginTop: 10 }}><summary className="muted">Notes from the input checks ({warn.length})</summary>
            <ul>{warn.map((w) => <li key={w}>{w}</li>)}</ul></details>)}
      </section>
      {lv.group_means && (
        <section className="card">
          <h2>Average levels per group</h2>
          <div className="table-wrap"><table>
            <thead><tr><th>Group</th>{shown.map((c) => <th key={c} className="num">{c}</th>)}</tr></thead>
            <tbody>{Object.entries(lv.group_means).map(([g, v]) => (
              <tr key={g}><td><strong>{g}</strong></td>{shown.map((c) => <td key={c} className="num">{pct(v[c], c === "mCG" ? 1 : 2)}</td>)}</tr>))}</tbody>
          </table></div>
          <button type="button" className="link small" onClick={() => go("levels")}>Every sample →</button>
        </section>)}
      {diff.ran && (
        <section className="card">
          <h2>Strongest differences</h2>
          <div className="figure-row">
            <div>
              <h3 style={{ marginTop: 0 }}>Regions (CpG methylation)</h3>
              <ul className="small">{(diff.top_dmrs ?? []).slice(0, 6).map((d) => <li key={d.region}>{d.region}: {d.difference > 0 ? "+" : ""}{Math.round(100 * d.difference)} points{d.gene ? `, near ${d.gene}` : ""}</li>)}
                {!(diff.top_dmrs ?? []).length && <li className="muted">none</li>}</ul>
            </div>
            <div>
              <h3 style={{ marginTop: 0 }}>Genes (gene-body m{diff.gene_ch_context ?? "CA"})</h3>
              <ul className="small">{(diff.top_genes_ch ?? []).slice(0, 6).map((g) => <li key={g.gene}><strong>{g.gene}</strong>: {g.difference > 0 ? "+" : ""}{(100 * g.difference).toFixed(1)} points (FDR {g.fdr.toPrecision(2)})</li>)}
                {!(diff.top_genes_ch ?? []).length && <li className="muted">none</li>}</ul>
            </div>
          </div>
          <button type="button" className="link small" onClick={() => go("regions")}>All regions and genes →</button>
        </section>)}
      {diff.reason && <Notice kind="info">No comparison between groups: {diff.reason}.</Notice>}
    </>
  );
}

function Levels({ jobId, ov }: { jobId: string; ov: WgbsOverview }) {
  const figs = (ov.figures ?? []).filter((f) => f.file.endsWith("trinucleotide_levels.png"));
  const explain = useExplainFigure();
  return (
    <>
      <VizCard url={`/api/wgbs/jobs/${jobId}/chart/levels`} name="methylation_levels" title="Methylation level of each sample"
        caption="One panel per sequence context (choose above the chart): the share of methylated reads at all cytosines of that context, per sample, coloured by group. mCG is usually 70-85% in mammalian tissue; mCA is a few percent in neurons and below 1-2% in most other cells." />
      {figs.map((f) => (
        <figure key={f.file} className="figure-card card"><img src={wgbsFileUrl(jobId, f.file)} alt={f.legend} style={{ width: "100%" }} />
          <figcaption className="small muted">{f.legend} <ExplainButton onClick={() => explain({ title: f.legend, caption: f.legend, summary: f.legend })} /></figcaption></figure>))}
      <VizCard url={`/api/wgbs/jobs/${jobId}/chart/pca`} name="pca" title="How the samples relate (PCA of CpG methylation)"
        caption="Each point is a sample; samples with similar CpG methylation sit close together. Samples of one group should cluster; one far from its group may be mislabelled, of poor quality or of a different cell mix." />
      <VizCard url={`/api/wgbs/jobs/${jobId}/chart/correlation`} name="correlation" title="Correlation between samples"
        caption="Pearson correlation of CpG methylation (sites covered in every sample)." />
    </>
  );
}

function Profiles({ jobId, ov }: { jobId: string; ov: WgbsOverview }) {
  const pr = (ov.summaries?.profiles ?? {}) as { ran?: boolean; genes?: number; profile_means?: Record<string, Record<string, number>> };
  const contexts = Object.keys(pr.profile_means ?? {}).filter((c) => ["CG", "CA", "CT", "CC", "CH"].includes(c));
  const [ctx, setCtx] = useState(contexts.includes("CA") ? "CA" : "CG");
  if (!pr.ran) return <Notice kind="info">No line plots: the analysis had no gene annotation (GTF) for this genome.</Notice>;
  const ordered = ["CG", "CA", "CT", "CC", "CH"].filter((c) => contexts.includes(c));
  return (
    <>
      <VizCard url={`/api/wgbs/jobs/${jobId}/chart/profile`} params={{ context: ctx }} name={`profile_m${ctx}`}
        title={`m${ctx} across genes`}
        controls={<div className="segmented">{ordered.map((c) => <button key={c} type="button" className={c === ctx ? "on" : ""} onClick={() => setCtx(c)}>m{c}</button>)}</div>}
        caption={`The average methylation of ${pr.genes ?? "all"} genes, from 2 kb upstream through the gene body (scaled to the same length; shaded) to 2 kb downstream, oriented by strand. Thin lines: samples; thick: group means. mCG dips at the start of genes (TSS); in neurons mCA builds up over gene bodies. Hover a line for its values.`} />
      <GeneTable jobId={jobId} />
    </>
  );
}

function GeneTable({ jobId, significantOnly = false }: { jobId: string; significantOnly?: boolean }) {
  const [q, setQ] = useState("");
  const [data, setData] = useState<{ rows: Row[]; total: number; tested: boolean } | null>(null);
  useEffect(() => {
    const t = window.setTimeout(() => api.wgbs.genes(jobId, q).then(setData).catch(() => setData({ rows: [], total: 0, tested: false })), 250);
    return () => window.clearTimeout(t);
  }, [jobId, q]);
  const rows = useMemo(() => (data?.rows ?? []).filter((r) => !significantOnly || r.significant), [data, significantOnly]);
  const cols = rows.length ? Object.keys(rows[0]).filter((c) => !["gene_id", "chr", "start", "end", "strand", "p"].includes(c)) : [];
  const s = useSort(rows, (r, k) => r[k]);
  const label = (c: string) => c.replace(/^body_/, "gene body ").replace(/^prom_/, "promoter ").replace(/_mean_/, " ").replace(/_/g, " ");
  const cell = (c: string, v: Row[string]) => v === null || v === undefined ? "–" : typeof v === "boolean" ? (v ? "yes" : "") :
    typeof v === "number" && (/_mean_|^difference$/.test(c)) ? (c === "difference" ? `${v > 0 ? "+" : ""}${(100 * v).toFixed(2)} pts` : pct(v, c.includes("CG") ? 1 : 2)) :
    typeof v === "number" ? Number(v.toPrecision(3)).toLocaleString() : String(v);
  return (
    <section className="card">
      <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
        <h2 style={{ margin: 0 }}>{significantOnly ? "Genes whose gene-body mCA differs" : "Every gene"}</h2>
        <span className="muted small">{significantOnly ? rows.length : data?.total ?? 0} genes</span>
        <span className="spacer" />
        <input type="search" placeholder="Search a gene" value={q} onChange={(e) => setQ(e.target.value)} style={{ minWidth: 200 }} />
      </div>
      {!data ? <p><span className="spinner" /> Loading…</p> : (
        <div className="table-wrap" style={{ maxHeight: 480, overflowY: "auto" }}><table>
          <thead><tr>{cols.map((c) => s.th(c, label(c), { num: typeof rows[0][c] === "number" }))}</tr></thead>
          <tbody>{s.sorted.slice(0, 400).map((r, i) => <tr key={String(r.gene_id ?? i)}>{cols.map((c) => <td key={c} className={typeof r[c] === "number" ? "num" : undefined}>
            {c === "gene_name" ? <strong>{String(r[c])}</strong> : cell(c, r[c])}</td>)}</tr>)}
            {!rows.length && <tr><td className="muted">No genes.</td></tr>}</tbody>
        </table></div>)}
    </section>
  );
}

function Regions({ jobId, ov }: { jobId: string; ov: WgbsOverview }) {
  const [d, setD] = useState<{ rows: Row[]; total: number } | null>(null);
  useEffect(() => { api.wgbs.dmrs(jobId).then(setD).catch(() => setD({ rows: [], total: 0 })); }, [jobId]);
  const diff = (ov.summaries?.differential ?? {}) as { rule?: string; case?: string; control?: string; n_genes_ch_tested?: number };
  const cs = diff.case ?? "case";
  const s = useSort(d?.rows ?? [], (r, k) => r[k], { key: "rank", dir: "asc" });
  const regionFigs = (ov.figures ?? []).filter((f) => /dmr_\d+\.png$/.test(f.file)).slice(0, 6);
  return (
    <>
      <VizCard url={`/api/wgbs/jobs/${jobId}/chart/dmrs`} name="dmrs" title="Differentially methylated regions"
        caption={`Each point is a region whose CpG methylation differs between ${cs} and ${diff.control ?? "control"} (${diff.rule ?? "DSS"}). Right: more methylated in ${cs}; up: longer regions. Hover for the region, its CpGs and the nearest gene.`} />
      <section className="card">
        <h2>Regions <span className="muted small">({d?.total ?? 0})</span></h2>
        {!d ? <p><span className="spinner" /> Loading…</p> : (
          <div className="table-wrap" style={{ maxHeight: 460, overflowY: "auto" }}><table>
            <thead><tr>{s.th("rank", "#", { num: true, firstDir: "asc" })}<th>Region</th>{s.th("difference", "Difference", { num: true })}{s.th("nCG", "CpGs", { num: true })}
              {s.th("length", "Length (bp)", { num: true })}<th>Promoter of</th><th>In gene</th>{s.th("nearest_gene", "Nearest gene")}{s.th("distance_to_gene", "Distance (bp)", { num: true })}</tr></thead>
            <tbody>{s.sorted.slice(0, 500).map((r) => (
              <tr key={String(r.rank)}><td className="num">{r.rank}</td><td className="small">{String(r.chr)}:{Number(r.start).toLocaleString()}-{Number(r.end).toLocaleString()}</td>
                <td className="num">{Number(r.difference) > 0 ? "+" : ""}{Math.round(100 * Number(r.difference))} pts</td><td className="num">{r.nCG}</td><td className="num">{r.length}</td>
                <td className="small">{r.promoter_of || ""}</td><td className="small">{r.in_gene_body || ""}</td><td><strong>{r.nearest_gene || ""}</strong></td>
                <td className="num">{r.distance_to_gene ?? ""}</td></tr>))}
              {!d.rows.length && <tr><td colSpan={9} className="muted">No differentially methylated regions.</td></tr>}</tbody>
          </table></div>)}
        <p className="muted small">Difference: mean CpG methylation in {cs} minus the reference, in percentage points.</p>
      </section>
      {regionFigs.length > 0 && (
        <section className="card">
          <h2>The strongest regions, CpG by CpG</h2>
          <div className="figure-grid">{regionFigs.map((f) => (
            <figure key={f.file} className="figure-card"><a href={wgbsFileUrl(jobId, f.file)} target="_blank" rel="noreferrer"><img src={wgbsFileUrl(jobId, f.file)} alt={f.legend} style={{ width: "100%" }} /></a>
              <figcaption className="small muted">{f.legend}</figcaption></figure>))}</div>
        </section>)}
      {(diff.n_genes_ch_tested ?? 0) > 0 && (
        <>
          <VizCard url={`/api/wgbs/jobs/${jobId}/chart/genes_ch`} name="genes_mCA" title="Genes whose gene-body mCA differs"
            caption={`Each point is a gene: its non-CpG (CA) methylation summed over the gene body, ${cs} minus the reference. Coloured: FDR < 0.05 and a difference of at least 1 point. mCA levels are small, so 1-5 points is a large change.`} />
          <GeneTable jobId={jobId} significantOnly />
        </>)}
    </>
  );
}

function Quality({ jobId, ov }: { jobId: string; ov: WgbsOverview }) {
  const [rows, setRows] = useState<Row[] | null>(null);
  useEffect(() => { api.wgbs.qc(jobId).then((r) => setRows(r.rows)).catch(() => setRows([])); }, [jobId]);
  const lv = (ov.summaries?.levels ?? {}) as { low_conversion?: string[]; low_coverage?: string[]; notes?: string[] };
  const sm = (ov.summaries?.samples ?? {}) as { closest_to_other_group?: string[] };
  const figs = (ov.figures ?? []).filter((f) => /cpg_coverage|mbias/.test(f.file));
  const explain = useExplainFigure();
  const cols = rows?.length ? ["sample_id", "group", "cpgs_covered", "cpg_mean_coverage", "pct_cpgs_min_coverage", "conversion", "spike_in_reads", "format"].filter((c) => c in rows[0]) : [];
  const s = useSort(rows ?? [], (r, k) => r[k]);
  const al = ov.alignment ?? [];
  const alCols = al.length ? ["sample_id", "reads", "mapping_efficiency_pct", "pct_duplicates_removed", "bismark_mCG_pct", "bismark_mCHH_pct"].filter((c) => c in al[0]) : [];
  const flags: [string, string[] | undefined][] = [["Bisulfite conversion below 99% (non-CpG levels inflated)", lv.low_conversion],
    ["Far fewer CpGs covered than the other samples", lv.low_coverage], ["Closest to a sample of another group (check the labels)", sm.closest_to_other_group]];
  return (
    <>
      <section className="card">
        <h2>Flags</h2>
        <ul>{flags.map(([label, v]) => <li key={label}><strong>{label}:</strong> {v?.length ? v.join(", ") : <span className="muted">none</span>}</li>)}</ul>
        {(lv.notes ?? []).length > 0 && <ul className="small muted">{lv.notes!.map((n) => <li key={n}>{n}</li>)}</ul>}
        <p className="muted small">Conversion is measured on the unmethylated lambda spike-in; without one it is not known ("–").</p>
      </section>
      {al.length > 0 && (
        <section className="card">
          <h2>Alignment</h2>
          <div className="table-wrap"><table>
            <thead><tr>{alCols.map((c) => <th key={c} className={c === "sample_id" ? undefined : "num"}>{c.replace(/_pct$/, " (%)").replace(/_/g, " ")}</th>)}</tr></thead>
            <tbody>{al.map((r) => <tr key={String(r.sample_id)}>{alCols.map((c) => <td key={c} className={c === "sample_id" ? undefined : "num"}>{typeof r[c] === "number" ? Number((r[c] as number).toPrecision(4)).toLocaleString() : String(r[c] ?? "")}</td>)}</tr>)}</tbody>
          </table></div>
        </section>)}
      <section className="card">
        <h2>Every sample</h2>
        {!rows ? <p><span className="spinner" /> Loading…</p> : (
          <div className="table-wrap"><table>
            <thead><tr>{cols.map((c) => s.th(c, c.replace(/^pct_cpgs_min_coverage$/, "% CpGs with enough reads").replace(/_/g, " "), { num: typeof rows[0][c] === "number" }))}</tr></thead>
            <tbody>{s.sorted.map((r) => <tr key={String(r.sample_id)}>{cols.map((c) => <td key={c} className={typeof r[c] === "number" ? "num" : undefined}>
              {c === "conversion" ? pct(r[c], 2) : typeof r[c] === "number" ? Number((r[c] as number).toPrecision(4)).toLocaleString() : String(r[c] ?? "")}</td>)}</tr>)}</tbody>
          </table></div>)}
      </section>
      <div className="figure-row">
        {figs.map((f) => (
          <figure key={f.file} className="figure-card"><img src={wgbsFileUrl(jobId, f.file)} alt={f.legend} style={{ width: "100%" }} />
            <figcaption className="small muted">{f.legend} <ExplainButton onClick={() => explain({ title: f.legend, caption: f.legend, summary: f.legend })} /></figcaption></figure>))}
      </div>
    </>
  );
}

function Report({ ov }: { ov: WgbsOverview }) {
  return (
    <>
      <section className="card"><h2>Report</h2>{ov.report ? <Markdown text={ov.report.replace(/^# .*\n/, "")} /> : <p className="muted">No report.</p>}</section>
      {ov.methods && <section className="card"><h2>Methods</h2><p className="muted small">Ready to adapt for a paper or a research report.</p><Markdown text={ov.methods.replace(/^# .*\n/, "")} /></section>}
    </>
  );
}

function Files({ jobId, ov }: { jobId: string; ov: WgbsOverview }) {
  const files = [
    ["W05_levels_qc/samples_qc.csv", "Methylation levels and quality per sample"], ["W05_levels_qc/context_levels.csv", "Levels per trinucleotide context and sample"],
    ["W06_regions_profiles/profiles.csv", "Line plot values (every sample, context and bin)"], ["W06_regions_profiles/genes_levels.csv", "Gene-body and promoter levels per gene"],
    ["W07_samples/pca.csv", "PCA coordinates"], ["W08_differential/dmrs.csv", "Differentially methylated regions"],
    ["W08_differential/dmls_significant.csv.gz", "Single CpGs that differ"], ["W08_differential/genes_ch_test.csv", "Gene-body mCA test, every gene"],
    ["W09_report/report.md", "Report"], ["W09_report/methods.md", "Methods"], ["provenance.json", "Versions and input checksums"],
  ];
  return (
    <section className="card">
      <h2>Downloads</h2>
      <ul>{files.map(([f, label]) => <li key={f}><a href={wgbsFileUrl(jobId, f, true)}>{label}</a> <span className="muted small">{f}</span></li>)}</ul>
      <p><a className="button" href={`/api/wgbs/jobs/${jobId}/download`}>Download results (.zip)</a> <span className="muted small">Without the large intermediate files (BAMs, cytosine reports), which stay on the server.</span></p>
      <h3>Figures (PNG; PDF and the numbers behind each next to it)</h3>
      <div className="figure-grid">
        {(ov.figures ?? []).map((f) => (
          <figure key={f.file} className="figure-card"><a href={wgbsFileUrl(jobId, f.file)} target="_blank" rel="noreferrer"><img src={wgbsFileUrl(jobId, f.file)} alt={f.legend} style={{ width: "100%" }} /></a>
            <figcaption className="small muted">{f.legend || f.file}</figcaption></figure>))}
      </div>
    </section>
  );
}

function WgbsCopilot({ ov }: { ov: WgbsOverview }) {
  const [t, setT] = useState<ScMessage[]>([]);
  const [busy, setBusy] = useState(false);
  const id = ov.job.id;
  useEffect(() => { api.wgbs.chat(id).then((x) => setT(x.transcript)).catch(() => undefined); }, [id]);
  const examples = useMemo(() => ov.done ? [
    ov.job.case ? `How does mCA differ between ${ov.job.case} and ${ov.job.control}?` : "What are the mCG and mCA levels of each sample?",
    "Which genes have the strongest differences?", "Is there any quality problem with the samples?"]
    : ["What is happening now?", "How long will it take?", "What will I get at the end?"], [ov.done, ov.job]);
  useCopilot({
    key: `wgbs:${id}`, title: `About this analysis: ${ov.job.title}`, examples,
    messages: t.map((m): DockMessage => ({ role: m.role === "guardrail" ? "guardrail" : m.role, text: m.text, files: m.files, model: m.model })),
    busy, busyText: "Reading the results…",
    send: async (text, model) => {
      setT((cur) => [...cur, { role: "user", text }]); setBusy(true);
      try { setT((await api.wgbs.ask(id, text, model)).transcript); }
      catch (e) { setT((cur) => [...cur, { role: "guardrail", text: (e as Error).message }]); }
      finally { setBusy(false); }
    },
    reset: async () => setT((await api.wgbs.resetChat(id)).transcript),
  });
  return null;
}
