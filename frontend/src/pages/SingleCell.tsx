import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, type ScInputInfo, type ScJob, type ScMessage, type ScSample, type ScStatus } from "../api";
import type { ChatModelId } from "../api";
import { useCopilot, useOpenCopilot, type DockMessage } from "../components/Copilot";
import { Badge, Notice } from "../components/common";
import ServerPicker, { pickLabel } from "../components/ServerPicker";
import { fmtTime } from "../format";

// Single-cell start page: choose the data (a folder of 10x outputs on the server, an .rds, or an upload), describe the
// experiment to the setup assistant, check the setup it fills in, start. The analysis is the code bank's scrna module.

const SETTING_LABELS: Record<string, string> = {
  cluster_resolution: "Cluster resolution (higher = more, smaller clusters)",
  padj_cutoff: "Adjusted p-value cutoff (DE)",
  log2fc_cutoff: "|log2 fold change| cutoff (DE)",
  max_mito_pct: "Maximum % mitochondrial UMIs per cell",
  annotation_label: "Cell-type labels (main = broad, fine = detailed)",
  doublet_method: "Doublet detection",
  normalisation: "Normalisation",
};

export default function SingleCell() {
  const navigate = useNavigate();
  const [status, setStatus] = useState<ScStatus | null>(null);
  const [jobs, setJobs] = useState<ScJob[]>([]);
  const [input, setInput] = useState<{ server?: string; upload_id?: string; label: string } | null>(null);
  const [info, setInfo] = useState<ScInputInfo | null>(null);
  const [sampleColumn, setSampleColumn] = useState("");
  const [picking, setPicking] = useState<"folder" | "rds" | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [messages, setMessages] = useState<(ScMessage & { notes?: string[] })[]>([]);
  const [groups, setGroups] = useState<Record<string, string>>({});
  const [donors, setDonors] = useState<Record<string, string>>({});
  const [ref, setRef] = useState("");
  const [test, setTest] = useState("");
  const [annotation, setAnnotation] = useState("auto");
  const [organism, setOrganism] = useState<string | null>(null);
  const [settings, setSettings] = useState<Record<string, string | number>>({});
  const [title, setTitle] = useState("");
  const [check, setCheck] = useState<{ ok: boolean; lines: { status: string; text: string }[] } | null>(null);
  const [origin, setOrigin] = useState<string | undefined>();
  // code bank v0.11.0: raw reads and other omics
  const [assay, setAssay] = useState<"cells" | "nuclei">("cells");
  const [bulk, setBulk] = useState<string | null>(null);
  const [bulkSamples, setBulkSamples] = useState<string | null>(null);
  const [bulkCondition, setBulkCondition] = useState("");
  const [layers, setLayers] = useState<string[]>([]);
  const [pickFor, setPickFor] = useState<"bulk" | "bulkSamples" | "layer" | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    api.sc.status().then(setStatus).catch((e) => setErr((e as Error).message));
    api.sc.jobs().then(setJobs).catch(() => undefined);
  }, []);

  const samples: ScSample[] = info?.samples ?? [];
  const levels = useMemo(() => Array.from(new Set(Object.values(groups).map((g) => g.trim()).filter(Boolean))).sort(), [groups]);
  useEffect(() => { setCheck(null); }, [groups, donors, ref, test, annotation, settings, sampleColumn, organism, assay, bulk, bulkSamples, bulkCondition, layers]);
  const genome = status?.genomes?.find((g) => g.species === organism);
  async function downloadGenome() {
    if (!organism) return;
    setBusy("genome"); setErr(null);
    try { await api.fastqReference(organism); setStatus(await api.sc.status()); } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  }

  async function inspect(next: { server?: string; upload_id?: string; label: string }, column = "") {
    setBusy("inspect"); setErr(null); setInfo(null);
    try {
      const i = await api.sc.inspect({ server: next.server, upload_id: next.upload_id, sample_column: column || undefined });
      setInput(next); setInfo(i); setSampleColumn(column);
      setGroups(Object.fromEntries(i.samples.map((s) => [s.sample, ""])));
      setDonors({});
    } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  }

  async function upload(f: File) {
    setBusy("upload"); setErr(null);
    try {
      const u = await api.sc.upload(f);
      await inspect({ upload_id: u.upload_id, label: `upload: ${f.name}` });
    } catch (e) { setErr((e as Error).message); setBusy(null); }
  }

  async function send(text: string, model?: ChatModelId) {
    if (!text || !samples.length || busy) return;
    const msgs: ScMessage[] = [...messages, { role: "user", text }];
    setMessages(msgs); setBusy("assist"); setErr(null);
    try {
      const p = await api.sc.assist(samples, msgs.filter((m) => m.role !== "guardrail"),
        { groups, donors, reference_level: ref, test_level: test, annotation_reference: annotation, settings }, model);
      setMessages([...msgs, { role: "assistant", text: p.reply, notes: p.notes, model: p.origin }]);
      if (Object.values(p.groups).some(Boolean)) setGroups(p.groups);
      setDonors(p.donors ?? {});
      if (p.reference_level) setRef(p.reference_level);
      if (p.test_level) setTest(p.test_level);
      setAnnotation(p.annotation_reference || "auto");
      setSettings(p.settings ?? {});
      if (p.organism) setOrganism(p.organism);
      setOrigin(p.origin);
    } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  }

  const spec = () => ({
    server: input?.server, upload_id: input?.upload_id, sample_column: sampleColumn || undefined, title: title.trim() || undefined,
    description: messages.filter((m) => m.role === "user").map((m) => m.text).join("\n\n"),
    groups, donors: Object.values(donors).some((d) => d.trim()) ? donors : {}, reference_level: ref, test_level: test,
    annotation_reference: annotation, organism, settings, setup_origin: origin, transcript: messages,
    assay: info?.kind === "fastq" ? assay : undefined, bulk_server: bulk ?? undefined, bulk_samples_server: bulk ? bulkSamples ?? undefined : undefined,
    bulk_condition: bulk && bulkSamples ? bulkCondition.trim() || undefined : undefined, extra_layers_server: layers,
  });

  async function runCheck() {
    setBusy("check"); setErr(null);
    try { setCheck(await api.sc.check(spec())); } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  }

  async function start() {
    setBusy("start"); setErr(null);
    try { const j = await api.sc.start(spec()); navigate(`/sc/${j.id}`); } catch (e) { setErr((e as Error).message); setBusy(null); }
  }

  // the setup assistant lives in the chat panel on the right, once there are samples to set up
  useCopilot(samples.length ? {
    key: "sc-setup", title: "Setup assistant: setting up your single-cell analysis",
    examples: ["PBMCs from 8 donors, each before and after interferon-beta. Which cell types respond?",
      "The samples ending in _ctrl are the controls; the donor is the first part of the name.",
      "Mouse spleen, knockout vs wild type, one mouse per sample."],
    messages: messages.map((m): DockMessage => m.role === "user" ? { role: "user", text: m.text } : {
      role: m.role === "guardrail" ? "guardrail" : "assistant", text: m.text,
      model: m.model === "rules" ? "built-in rules" : m.model,
      extra: m.notes?.length ? <>{m.notes.map((n) => <p key={n} className="muted small" style={{ margin: "4px 0 0" }}>⚠ {n}</p>)}</> : undefined }),
    busy: busy === "assist", busyText: "Setting up…",
    send: (text, model) => { send(text, model); },
    reset: () => setMessages([]),
    footnote: "The assistant fills in groups, donors and the cell-type reference in step 3; you can change anything. It cannot leave samples out, choose methods or decide what the cells are.",
  } : null);
  const openChat = useOpenCopilot();

  const fillFrom = (col: string, target: "groups" | "donors") => {
    const m = Object.fromEntries(samples.map((s) => [s.sample, s.values?.[col] ?? ""]));
    if (target === "groups") setGroups(m); else setDonors(m);
  };

  return (
    <>
      <h1>Single-cell RNA-seq</h1>
      <p className="muted">
        From raw reads or 10x count matrices to cell types and what changes in each. The code bank's single-cell module removes
        poor-quality cells and doublets, clusters the cells, names cell types from a reference, tests whether cell-type proportions
        change, and compares the groups within each cell type (pseudobulk DESeq2, with samples, not cells, as the replicates).
        {status?.v011 && <> It also finds cell-cell communication and, with other omics of the same samples, shared factors; from raw
        reads also RNA velocity, splicing and poly(A) site usage per cell type.</>}
      </p>
      {status && !status.available && <Notice kind="warning">{status.why}</Notice>}
      {err && <Notice kind="fail">{err}</Notice>}

      <section className="card">
        <h2>1. Your data</h2>
        <p className="muted small">One 10x output per sample (a folder with <code>matrix.mtx.gz</code>, <code>features.tsv.gz</code>,{" "}
          <code>barcodes.tsv.gz</code>, or a <code>.h5</code> file), all in one folder named by sample; or one Seurat object /
          SingleCellExperiment saved as <code>.rds</code>{status?.v011 && <>; or the raw reads: FASTQ files named as Cell Ranger expects
          (<code>sample_S1_L001_R1_001.fastq.gz</code> and <code>_R2_</code>), in one folder or one folder per sample</>}. Large data: copy it
          to the server and choose it here (nothing is copied again).</p>
        <div className="row" style={{ flexWrap: "wrap", gap: 8 }}>
          <button type="button" className="secondary" onClick={() => setPicking("folder")} disabled={busy !== null}>Choose a folder on the server</button>
          <button type="button" className="secondary" onClick={() => setPicking("rds")} disabled={busy !== null}>Choose an .rds on the server</button>
          <input ref={fileInput} type="file" hidden accept=".zip,.rds" onChange={(e) => { const f = e.target.files?.[0]; if (f) upload(f); e.target.value = ""; }} />
          <button type="button" className="secondary" onClick={() => fileInput.current?.click()} disabled={busy !== null}>Upload a .zip or .rds</button>
          {busy === "upload" && <span className="muted small"><span className="spinner" /> Uploading…</span>}
          {busy === "inspect" && <span className="muted small"><span className="spinner" /> Reading the samples…</span>}
        </div>
        {picking && <ServerPicker mode={picking === "folder" ? "folder" : "file"} accept={picking === "rds" ? [".rds"] : []}
          onClose={() => setPicking(null)} onPick={(t) => { setPicking(null); if (t[0]) inspect({ server: t[0], label: pickLabel(t[0]) }); }} />}
        {input && info && (
          <div style={{ marginTop: 10 }}>
            <p className="small" style={{ margin: 0 }}><strong>{input.label}</strong>{" "}
              {info.kind === "rds" ? <span className="muted">· {info.object}, {info.n_cells?.toLocaleString()} cells, {info.n_genes?.toLocaleString()} genes</span>
                : info.kind === "fastq" ? <span className="muted">· raw reads: {samples.length} samples, {samples.reduce((a, s) => a + (s.lanes ?? 0), 0)} lane(s),
                  {" "}{samples.reduce((a, s) => a + (s.size_gb ?? 0), 0).toFixed(1)} GB (mapped and counted with STARsolo first)</span>
                : <span className="muted">· {samples.length} samples{samples.every((s) => s.cells) ? `, ${samples.reduce((a, s) => a + (s.cells ?? 0), 0).toLocaleString()} cells` : ""}</span>}
            </p>
            {info.skipped.length > 0 && <p className="muted small" style={{ margin: "4px 0 0" }}>Not a 10x sample (ignored): {info.skipped.join(", ")}</p>}
            {info.kind === "rds" && (
              <label className="field" style={{ marginTop: 8, maxWidth: 420 }}>
                <span>Which cell-metadata column names each cell's sample?</span>
                <select value={sampleColumn} onChange={(e) => inspect(input, e.target.value)}>
                  <option value="">Choose…</option>
                  {Object.entries(info.columns).map(([c, v]) => <option key={c} value={c}>{c} ({v.length}{v.length >= 200 ? "+" : ""} values)</option>)}
                </select>
              </label>
            )}
          </div>
        )}
      </section>

      <section className="card start-chat">
        <h2>2. Describe your experiment</h2>
        {samples.length ? (
          <>
            <p style={{ marginTop: 0 }}>Tell the <strong>setup assistant</strong> in the chat on the right about your experiment, in your own words.
              It fills in the groups, donors and cell-type reference in step 3 for you to check.</p>
            {messages.length === 0 && <button type="button" onClick={() => openChat("PBMCs from 8 donors, each before and after interferon-beta. Which cell types respond?")}>✦ Describe it in the chat</button>}
            {messages.length > 0 && <p className="muted small" style={{ marginBottom: 0 }}>{messages.filter((m) => m.role === "user").length} message(s) in the chat so far. Ask it for changes there, or edit step 3 directly.</p>}
          </>
        ) : <p className="muted" style={{ margin: 0 }}>Choose your data first (step 1): the assistant needs the sample names.</p>}
      </section>

      {samples.length > 0 && (
        <section className="card">
          <h2>3. Setup</h2>
          {info?.kind === "rds" && (info.sample_columns?.length ?? 0) > 0 && (
            <p className="small muted">Fill from the cell metadata:{" "}
              {info.sample_columns!.map((c) => (
                <span key={c} style={{ marginRight: 10 }}>{c}: <button type="button" className="link" onClick={() => fillFrom(c, "groups")}>as groups</button>
                  {" / "}<button type="button" className="link" onClick={() => fillFrom(c, "donors")}>as donors</button></span>))}
            </p>
          )}
          <div className="table-wrap">
            <table>
              <thead><tr><th>Sample</th><th>{info?.kind === "fastq" ? "Reads" : "Cells"}</th><th>Group</th><th>Donor <span className="muted small">(paired designs)</span></th></tr></thead>
              <tbody>{samples.map((s) => (
                <tr key={s.sample}>
                  <td>{s.sample}</td>
                  <td className="num">{info?.kind === "fastq" ? `${s.lanes} lane(s), ${s.size_gb} GB` : s.cells?.toLocaleString() ?? ""}</td>
                  <td><input type="text" value={groups[s.sample] ?? ""} aria-label={`Group of ${s.sample}`} list="sc-groups"
                    onChange={(e) => setGroups({ ...groups, [s.sample]: e.target.value })} style={{ maxWidth: 160 }} /></td>
                  <td><input type="text" value={donors[s.sample] ?? ""} aria-label={`Donor of ${s.sample}`}
                    onChange={(e) => setDonors({ ...donors, [s.sample]: e.target.value })} style={{ maxWidth: 140 }} /></td>
                </tr>))}
              </tbody>
            </table>
            <datalist id="sc-groups">{levels.map((l) => <option key={l} value={l} />)}</datalist>
          </div>
          <div className="row" style={{ flexWrap: "wrap", gap: 12, marginTop: 12 }}>
            <label className="field"><span>Control group</span>
              <select value={ref} onChange={(e) => setRef(e.target.value)}><option value="">Choose…</option>{levels.map((l) => <option key={l}>{l}</option>)}</select></label>
            <label className="field"><span>Compared group</span>
              <select value={test} onChange={(e) => setTest(e.target.value)}><option value="">Choose…</option>{levels.filter((l) => l !== ref).map((l) => <option key={l}>{l}</option>)}</select></label>
            <label className="field" style={{ minWidth: 280 }}><span>Cell-type reference</span>
              <select value={annotation} onChange={(e) => setAnnotation(e.target.value)}>
                {Object.entries(status?.references ?? { auto: "Automatic" }).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
            {info?.kind === "fastq" && <>
              <label className="field"><span>Species (genome to map to)</span>
                <select value={organism ?? ""} onChange={(e) => setOrganism(e.target.value || null)}>
                  <option value="">Choose…</option>{(status?.genomes ?? []).map((g) => <option key={g.species} value={g.species}>{g.label}</option>)}</select>
                {genome && !genome.ready && <span className="small">{genome.downloading ? <><span className="spinner" /> downloading the genome…</>
                  : <button type="button" className="link" onClick={downloadGenome} disabled={busy !== null}>download this genome (once)</button>}</span>}</label>
              <label className="field"><span>Cells or nuclei</span>
                <select value={assay} onChange={(e) => setAssay(e.target.value as "cells" | "nuclei")}>
                  <option value="cells">Single cells</option><option value="nuclei">Single nuclei (count intronic reads too)</option></select></label>
            </>}
            <label className="field"><span>Name (optional)</span>
              <input type="text" value={title} onChange={(e) => setTitle(e.target.value)} placeholder={ref && test ? `${test} vs ${ref}` : ""} /></label>
          </div>
          <details className="small" style={{ marginTop: 10 }}>
            <summary className="muted">More settings{Object.keys(settings).length ? ` (${Object.keys(settings).length} changed)` : ""}</summary>
            <div className="row" style={{ flexWrap: "wrap", gap: 12, marginTop: 8 }}>
              {Object.entries(status?.settings ?? {}).map(([k, v]) => (
                <label key={k} className="field" style={{ minWidth: 220 }}><span>{SETTING_LABELS[k] ?? k}</span>
                  {typeof v[0] === "string"
                    ? <select value={String(settings[k] ?? "")} onChange={(e) => setSettings(setOrDrop(settings, k, e.target.value))}>
                        <option value="">default</option>{v.map((o) => <option key={String(o)}>{String(o)}</option>)}</select>
                    : <input type="number" step="any" min={Number(v[0])} max={Number(v[1])} value={String(settings[k] ?? "")} placeholder="default"
                        onChange={(e) => setSettings(setOrDrop(settings, k, e.target.value === "" ? "" : Number(e.target.value)))} />}
                </label>))}
            </div>
          </details>
          {status?.v011 && (
            <details className="small" style={{ marginTop: 10 }} open={Boolean(bulk || layers.length)}>
              <summary className="muted">Other omics of these samples, and bulk RNA-seq (optional){bulk || layers.length ? ` (${(bulk ? 1 : 0) + layers.length} file(s))` : ""}</summary>
              <p className="muted" style={{ margin: "8px 0" }}>
                <strong>Extra layers</strong>: other measurements of the same samples (lipids, metabolites, proteins, methylation ...), one CSV per
                kind: features in rows, one column per sample, named as in the table above. With 6 or more samples, MOFA2 looks for factors
                shared across them and the cell types.{" "}<strong>Bulk RNA-seq</strong>: a counts table (genes in rows, one column per bulk
                sample; e.g. from the bulk workspace): each bulk sample's cell-type shares are estimated from this study's cell types.</p>
              <div className="row" style={{ flexWrap: "wrap", gap: 8, alignItems: "center" }}>
                {layers.map((l) => <span key={l} className="chip">{pickLabel(l)} <button type="button" className="link" aria-label={`Remove ${pickLabel(l)}`}
                  onClick={() => setLayers(layers.filter((x) => x !== l))}>×</button></span>)}
                <button type="button" className="secondary" onClick={() => setPickFor("layer")} disabled={busy !== null}>+ Add an extra layer</button>
              </div>
              <div className="row" style={{ flexWrap: "wrap", gap: 8, alignItems: "center", marginTop: 8 }}>
                {bulk ? <span className="chip">bulk counts: {pickLabel(bulk)} <button type="button" className="link" aria-label="Remove the bulk counts"
                  onClick={() => { setBulk(null); setBulkSamples(null); }}>×</button></span>
                  : <button type="button" className="secondary" onClick={() => setPickFor("bulk")} disabled={busy !== null}>Choose bulk RNA-seq counts</button>}
                {bulk && (bulkSamples ? <span className="chip">bulk samples: {pickLabel(bulkSamples)} <button type="button" className="link" aria-label="Remove the bulk sample table"
                  onClick={() => setBulkSamples(null)}>×</button></span>
                  : <button type="button" className="secondary" onClick={() => setPickFor("bulkSamples")} disabled={busy !== null}>Bulk sample table (optional: compares groups)</button>)}
                {bulk && bulkSamples && <label className="field" style={{ minWidth: 200 }}><span>Group column of the bulk table</span>
                  <input type="text" value={bulkCondition} onChange={(e) => setBulkCondition(e.target.value)} placeholder="the second column" /></label>}
              </div>
              {pickFor && <ServerPicker mode="file" accept={[".csv", ".tsv", ".txt", ".gz"]} onClose={() => setPickFor(null)}
                onPick={(t) => { const f = t[0]; setPickFor(null); if (!f) return;
                  if (pickFor === "layer") setLayers(layers.includes(f) ? layers : [...layers, f]);
                  else if (pickFor === "bulk") setBulk(f); else setBulkSamples(f); }} />}
            </details>
          )}
          <div className="row" style={{ marginTop: 14, gap: 8 }}>
            <button className="secondary" onClick={runCheck} disabled={busy !== null || !ref || !test}>
              {busy === "check" ? <><span className="spinner" /> Checking…</> : "Check the setup"}</button>
            <button onClick={start} disabled={busy !== null || !check?.ok}>
              {busy === "start" ? <><span className="spinner" /> Starting…</> : "Start the analysis"}</button>
          </div>
          {check && (
            <ul className="check-list" style={{ marginTop: 10 }}>
              {check.lines.map((l, i) => <li key={i}><Badge status={l.status === "note" ? "warning" : l.status} label={l.status} /><span>{l.text}</span></li>)}
            </ul>
          )}
        </section>
      )}

      {jobs.length > 0 && (
        <section className="card">
          <h2>Your single-cell analyses</h2>
          <ul className="check-list">
            {jobs.map((j) => (
              <li key={j.id}><Badge status={j.status} /><Link to={`/sc/${j.id}`}>{j.title}</Link>
                <span className="muted small">{j.samples?.length} samples · {fmtTime(j.created)}</span></li>))}
          </ul>
        </section>
      )}
    </>
  );
}

function setOrDrop(s: Record<string, string | number>, k: string, v: string | number) {
  const next = { ...s };
  if (v === "") delete next[k]; else next[k] = v;
  return next;
}
