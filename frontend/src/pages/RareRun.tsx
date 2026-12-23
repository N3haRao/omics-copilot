import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, rareFileUrl, type RareCandidate, type RareOverview, type ScMessage } from "../api";
import { useCopilot, useOpenCopilot, type DockMessage } from "../components/Copilot";
import { ExplainButton, VizCard } from "../components/FigureCard";
import { useExplainFigure } from "../components/Copilot";
import { useSort } from "../components/SortTable";
import { Badge, Markdown, Notice, Tabs } from "../components/common";
import { fmtTime } from "../format";

// One rare-disease analysis: progress while it runs, then one tab per patient (ranked candidate genes with all their
// evidence, and interactive plots of expression, splicing and one-copy expression), sample quality, the report and the
// downloads, with the results chat on the right.

type Tab = "overview" | "patient" | "quality" | "report" | "files";

export default function RareRun() {
  const { jobId = "" } = useParams();
  const [ov, setOv] = useState<RareOverview | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("overview");
  const [proband, setProband] = useState("");

  useEffect(() => {
    let live = true;
    let t: number | undefined;
    const load = () => api.rare.job(jobId).then((o) => {
      if (!live) return;
      setOv(o);
      if (!["success", "success_with_errors", "failed", "cancelled", "interrupted"].includes(o.job.status)) t = window.setTimeout(load, 4000);
    }).catch((e) => setErr((e as Error).message));
    load();
    return () => { live = false; window.clearTimeout(t); };
  }, [jobId]);
  useEffect(() => { if (ov?.job.probands?.length && !proband) setProband(ov.job.probands[0]); }, [ov, proband]);

  if (err) return <Notice kind="fail">{err}</Notice>;
  if (!ov) return <p><span className="spinner" /> Loading…</p>;
  const job = ov.job;
  const pick = (p: string) => { setProband(p); setTab("patient"); };

  return (
    <>
      <p className="small"><Link to="/rare">← Rare disease</Link></p>
      <div className="row" style={{ flexWrap: "wrap" }}>
        <h1 style={{ margin: 0 }}>{job.title}</h1><Badge status={job.status} />
        <span className="spacer" />
        {ov.done && <a className="button secondary" href={`/api/rare/jobs/${jobId}/download`}>Download everything (.zip)</a>}
      </div>
      <p className="muted small">{job.probands.length} patient{job.probands.length === 1 ? "" : "s"} ({job.probands.join(", ")}) against {job.n_samples - job.probands.length} samples
        {job.candidate_genes?.length ? ` · gene panel: ${job.candidate_genes.join(", ")}` : ""} · started {fmtTime(job.created)}{job.finished ? ` · finished ${fmtTime(job.finished)}` : ""}</p>
      <RareCopilot ov={ov} />
      {!ov.done && <Progress ov={ov} onCancel={async () => { await api.rare.cancel(jobId); setOv(await api.rare.job(jobId)); }} />}
      {ov.done && (
        <>
          <Tabs<Tab> active={tab} onChange={setTab} tabs={[
            { id: "overview", label: "Overview" }, { id: "patient", label: "Candidate genes" }, { id: "quality", label: "Sample quality" },
            { id: "report", label: "Report & methods" }, { id: "files", label: "Downloads" }]} />
          {tab === "overview" && <Overview ov={ov} onPatient={pick} />}
          {tab === "patient" && (
            <>
              {job.probands.length > 1 && (
                <div className="segmented" style={{ margin: "8px 0" }}>
                  {job.probands.map((p) => <button key={p} type="button" className={p === proband ? "on" : ""} onClick={() => setProband(p)}>{p}</button>)}
                </div>)}
              {proband && <Patient jobId={jobId} proband={proband} ov={ov} />}
            </>)}
          {tab === "quality" && <Quality jobId={jobId} ov={ov} />}
          {tab === "report" && <Report ov={ov} />}
          {tab === "files" && <Files jobId={jobId} ov={ov} />}
        </>
      )}
    </>
  );
}

function Progress({ ov, onCancel }: { ov: RareOverview; onCancel: () => void }) {
  const running = ["queued", "running"].includes(ov.job.status);
  const icon = (s: string) => s === "done" ? "✓" : s === "running" ? <span className="spinner" /> : s === "failed" ? "✗" : "·";
  const done = ov.progress.filter((p) => p.status === "done").length;
  return (
    <section className="card">
      {ov.job.error && <Notice kind="fail">{ov.job.error}</Notice>}
      {running && (
        <div className="row"><strong>{Math.round((done / ov.progress.length) * 100)}%</strong>
          <span className="muted small">The page updates by itself. Usually 5-15 minutes for about 100 samples; counting reads from BAM files takes longer.</span>
          <span className="spacer" /><button className="secondary" onClick={onCancel}>Cancel</button></div>)}
      <ul className="progress-list">
        {ov.progress.map((s) => (
          <li key={s.name}><span style={{ width: 20 }}>{icon(s.status)}</span>
            <div><strong>{s.text}</strong>{s.seconds ? <span className="muted small"> · {Math.round(s.seconds)} s</span> : null}</div></li>))}
      </ul>
    </section>
  );
}

type PerProband = { n_candidates?: number; with_two_or_more_signals?: number; top?: { gene: string; signals: number; expression?: string; splicing?: string; mae?: string }[] };

function Overview({ ov, onPatient }: { ov: RareOverview; onPatient: (p: string) => void }) {
  const openChat = useOpenCopilot();
  const per = ((ov.summaries?.candidates ?? {}) as { per_proband?: Record<string, PerProband> }).per_proband ?? {};
  const warn = ov.run_summary?.warnings ?? [];
  return (
    <>
      <section className="card">
        <h2>In short</h2>
        <ul>{(ov.headline ?? []).map((h) => <li key={h}>{h}</li>)}</ul>
        <p className="muted small">An outlier is unusual compared with this cohort: evidence to review, not a diagnosis. The strongest leads have two or more
          independent RNA signals, a rare variant nearby, and no similar signal in unaffected people. Confirm a candidate with an independent method.</p>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          <button type="button" className="secondary" onClick={() => openChat("Summarise the findings for each patient in plain words.")}>Ask PoleStarAI to summarise</button>
        </div>
        {warn.length > 0 && (
          <details className="small" style={{ marginTop: 10 }}><summary className="muted">Notes from the input checks ({warn.length})</summary>
            <ul>{warn.map((w) => <li key={w}>{w}</li>)}</ul></details>)}
      </section>
      <section className="card">
        <h2>Patients</h2>
        <div className="table-wrap"><table>
          <thead><tr><th>Patient</th><th className="num">Genes with a signal</th><th className="num">With 2+ signals</th><th>Top candidates</th><th /></tr></thead>
          <tbody>{ov.job.probands.map((p) => { const v = per[p] ?? {}; return (
            <tr key={p}><td><strong>{p}</strong></td><td className="num">{v.n_candidates ?? 0}</td><td className="num">{v.with_two_or_more_signals ?? 0}</td>
              <td className="small">{(v.top ?? []).slice(0, 4).map((t) => t.gene + (t.signals >= 2 ? " ★" : "")).join(", ") || "–"}</td>
              <td><button type="button" className="link" onClick={() => onPatient(p)}>Open</button></td></tr>); })}</tbody>
        </table></div>
        <p className="muted small">★ two or more independent RNA signals (expression, splicing, one-copy expression).</p>
      </section>
    </>
  );
}

function Patient({ jobId, proband, ov }: { jobId: string; proband: string; ov: RareOverview }) {
  const [rows, setRows] = useState<RareCandidate[] | null>(null);
  const [q, setQ] = useState("");
  useEffect(() => {
    setRows(null);
    api.rare.candidates(jobId, proband).then((r) => setRows(r.rows)).catch(() => setRows([]));
  }, [jobId, proband]);
  const shown = useMemo(() => (rows ?? []).filter((r) => !q || r.gene.toLowerCase().includes(q.toLowerCase())), [rows, q]);
  const s = useSort(shown, (r, k) => (r as unknown as Record<string, unknown>)[k], { key: "rank", dir: "asc" });
  const an = ((ov.summaries?.candidates ?? {}) as { analyses?: Record<string, boolean> }).analyses ?? {};
  const dash = (x: string | null | undefined) => (x ? x : <span className="muted">–</span>);
  return (
    <>
      <section className="card">
        <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
          <h2 style={{ margin: 0 }}>Candidate genes for {proband}</h2>
          <span className="muted small">{rows?.length ?? 0} genes with an RNA signal or in the gene panel</span>
          <span className="spacer" />
          <input type="search" placeholder="Search a gene" value={q} onChange={(e) => setQ(e.target.value)} style={{ minWidth: 200 }} />
        </div>
        <p className="muted small" style={{ marginTop: 6 }}>Ranked by the number of independent RNA signals, then gene-panel genes, then genes with a rare variant nearby,
          then the strongest evidence. One-copy expression that is common in the cohort (imprinting, X-inactivation) is shown but not counted.</p>
        {!rows ? <p><span className="spinner" /> Loading…</p> : (
          <div className="table-wrap" style={{ maxHeight: 560, overflowY: "auto" }}><table>
            <thead><tr>{s.th("rank", "#", { num: true, firstDir: "asc" })}{s.th("gene", "Gene")}{s.th("n_rna_signals", "Signals", { num: true })}
              <th>Expression</th><th>Splicing</th><th>One copy only</th>{s.th("rare_variants", "Rare variants nearby", { num: true })}<th>Seen in others</th></tr></thead>
            <tbody>{s.sorted.map((r) => (
              <tr key={r.gene}>
                <td className="num">{r.rank}</td>
                <td><strong>{r.gene}</strong>{r.candidate_panel ? <span className="badge pass" style={{ marginLeft: 6 }}>panel</span> : null}</td>
                <td className="num">{r.n_rna_signals}{r.n_rna_signals >= 2 ? " ★" : ""}</td>
                <td className="small">{dash(r.expression)}</td><td className="small">{dash(r.splicing)}</td>
                <td className="small">{dash(r.mae)}</td>
                <td className="small">{r.rare_variants === null || r.rare_variants === undefined ? <span className="muted">no VCF</span>
                  : r.rare_variants > 0 ? <span title={r.variant_list ?? ""}>{r.rare_variants}: {r.variant_list}</span> : "none"}</td>
                <td className="small">{[r.same_outlier_in_family ? `family: ${r.same_outlier_in_family}` : "", `${r.same_outlier_in_cohort ?? 0} in cohort`].filter(Boolean).join("; ")}</td>
              </tr>))}
              {!s.sorted.length && <tr><td colSpan={8} className="muted">No gene with an RNA signal for this patient.</td></tr>}
            </tbody>
          </table></div>)}
      </section>
      {an.expression && <VizCard url={`/api/rare/jobs/${jobId}/chart/expression`} params={{ proband }} name={`expression_${proband}`}
        title={`Genes expressed abnormally in ${proband}`}
        caption={`Each point is a gene. Left: lower than expected for ${proband}; right: higher; up: stronger evidence. Coloured points are outliers `
          + `(OUTRIDER, sample-wise FDR < 0.05) compared with the cohort; green: genes of the gene panel. Hover for numbers, drag to zoom.`} />}
      {an.splicing && <VizCard url={`/api/rare/jobs/${jobId}/chart/splicing`} params={{ proband }} name={`splicing_${proband}`}
        title={`Abnormal splicing in ${proband}`}
        caption="Each point is an intron. The x axis is how much more (right) or less (left) the intron is used than expected (Intron Jaccard Index, FRASER 2); up: stronger evidence. Orange: splicing outliers." />}
      {an.mae && <VizCard url={`/api/rare/jobs/${jobId}/chart/mae`} params={{ proband }} name={`mae_${proband}`}
        title={`One-copy expression in ${proband}`}
        caption="Each point is a heterozygous DNA position. Both copies expressed: near 0.5. Coloured: one allele carries at least 80% of the reads (significant); orange = only the alternative allele expressed, which points to a problem on the other copy." />}
    </>
  );
}

function Quality({ jobId, ov }: { jobId: string; ov: RareOverview }) {
  const [rows, setRows] = useState<Record<string, unknown>[] | null>(null);
  useEffect(() => { api.rare.qc(jobId).then((r) => setRows(r.rows)).catch(() => setRows([])); }, [jobId]);
  const qc = (ov.qc ?? {}) as Record<string, string[]>;
  const flags: [string, string][] = [["low_library", "Low library size"], ["sex_mismatch", "Sex in the RNA differs from the sheet"],
    ["pca_outliers", "Far from the cohort (PCA)"], ["identity_flags", "DNA and RNA may not be the same person"]];
  const figs = (ov.figures ?? []).filter((f) => f.file.includes("R02_qc_identity") || f.file.endsWith("outliers_per_sample.png"));
  const explain = useExplainFigure();
  const s = useSort(rows ?? [], (r, k) => r[k], { key: "role", dir: "desc" });
  const cols = rows?.length ? ["sample_id", "role", "library_size", "genes_detected", "sex_reported", "sex_rna", "pca_distance", "dna_rna_concordance"].filter((c) => c in rows[0]) : [];
  return (
    <>
      <section className="card">
        <h2>Flags</h2>
        <ul>{flags.map(([k, label]) => <li key={k}><strong>{label}:</strong> {(qc[k] ?? []).length ? (qc[k] as string[]).join(", ") : <span className="muted">none</span>}</li>)}</ul>
        <p className="muted small">Flagged samples are not removed: a patient's own disease can make their RNA look unusual. Check them before trusting their results.</p>
      </section>
      <div className="figure-row">
        {figs.map((f) => (
          <figure key={f.file} className="figure-card"><img src={rareFileUrl(jobId, f.file)} alt={f.legend} style={{ width: "100%" }} />
            <figcaption className="small muted">{f.legend} <ExplainButton onClick={() => explain({ title: f.legend, caption: f.legend, summary: f.legend })} /></figcaption></figure>))}
      </div>
      <section className="card">
        <h2>Every sample</h2>
        {!rows ? <p><span className="spinner" /> Loading…</p> : (
          <div className="table-wrap" style={{ maxHeight: 460, overflowY: "auto" }}><table>
            <thead><tr>{cols.map((c) => s.th(c, c.replace(/_/g, " "), { num: typeof rows[0][c] === "number" }))}</tr></thead>
            <tbody>{s.sorted.map((r) => <tr key={String(r.sample_id)}>{cols.map((c) => <td key={c} className={typeof r[c] === "number" ? "num" : undefined}>
              {typeof r[c] === "number" ? Number((r[c] as number).toPrecision(4)).toLocaleString() : String(r[c] ?? "")}</td>)}</tr>)}</tbody>
          </table></div>)}
      </section>
    </>
  );
}

function Report({ ov }: { ov: RareOverview }) {
  return (
    <>
      <section className="card"><h2>Report</h2>{ov.report ? <Markdown text={ov.report.replace(/^# .*\n/, "")} /> : <p className="muted">No report.</p>}</section>
      {ov.methods && <section className="card"><h2>Methods</h2><p className="muted small">Ready to adapt for a paper or a research report.</p><Markdown text={ov.methods.replace(/^# .*\n/, "")} /></section>}
    </>
  );
}

function Files({ jobId, ov }: { jobId: string; ov: RareOverview }) {
  const files = [
    ["R06_candidates/candidates_all.csv", "Candidate genes of every patient (all evidence)"],
    ["R03_expression_outliers/outliers.csv", "Expression outliers of every sample"],
    ["R04_splicing_outliers/outliers.csv", "Splicing outliers of every sample"],
    ["R05_monoallelic/mae_results.csv", "One-copy expression sites of the patients"],
    ["R02_qc_identity/qc_samples.csv", "Quality and identity per sample"],
    ["R07_report/report.md", "Report"], ["R07_report/methods.md", "Methods"],
  ];
  return (
    <section className="card">
      <h2>Downloads</h2>
      <ul>{files.map(([f, label]) => <li key={f}><a href={rareFileUrl(jobId, f, true)}>{label}</a> <span className="muted small">{f}</span></li>)}</ul>
      <p><a className="button" href={`/api/rare/jobs/${jobId}/download`}>Download everything (.zip)</a></p>
      <h3>Figures</h3>
      <div className="figure-grid">
        {(ov.figures ?? []).map((f) => (
          <figure key={f.file} className="figure-card"><a href={rareFileUrl(jobId, f.file)} target="_blank" rel="noreferrer"><img src={rareFileUrl(jobId, f.file)} alt={f.legend} style={{ width: "100%" }} /></a>
            <figcaption className="small muted">{f.legend || f.file}</figcaption></figure>))}
      </div>
    </section>
  );
}

function RareCopilot({ ov }: { ov: RareOverview }) {
  const [t, setT] = useState<ScMessage[]>([]);
  const [busy, setBusy] = useState(false);
  const id = ov.job.id;
  useEffect(() => { api.rare.chat(id).then((x) => setT(x.transcript)).catch(() => undefined); }, [id]);
  const first = ov.job.probands[0] ?? "the patient";
  const examples = useMemo(() => ov.done ? [`What are the strongest candidate genes for ${first}?`,
    ov.job.candidate_genes?.length ? `Is ${ov.job.candidate_genes[0]} abnormal in ${first}?` : `Is there abnormal splicing in ${first}?`,
    "Which samples were flagged in quality control, and does it matter?"] : ["What is happening now?", "How long will it take?", "What will I get at the end?"], [ov.done, ov.job, first]);
  useCopilot({
    key: `rare:${id}`, title: `About this analysis: ${ov.job.title}`, examples,
    messages: t.map((m): DockMessage => ({ role: m.role === "guardrail" ? "guardrail" : m.role, text: m.text, files: m.files, model: m.model })),
    busy, busyText: "Reading the results…",
    send: async (text, model) => {
      setT((cur) => [...cur, { role: "user", text }]); setBusy(true);
      try { setT((await api.rare.ask(id, text, model)).transcript); }
      catch (e) { setT((cur) => [...cur, { role: "guardrail", text: (e as Error).message }]); }
      finally { setBusy(false); }
    },
    reset: async () => setT((await api.rare.resetChat(id)).transcript),
  });
  return null;
}
