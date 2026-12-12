import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { api, extraFileUrl, type ExtraAnalysis, type ExtraColumn, type ExtraForm, type FromFastq, type Job } from "../api";
import { Badge, Markdown, Notice } from "./common";
import ServerPicker, { pickLabel } from "./ServerPicker";
import { useNavigate } from "react-router-dom";
import { fmtNum, fmtP } from "../format";
import { useSort } from "./SortTable";
import { FigureCards } from "./FigureCard";

// Every optional analysis here is drawn from the code bank's manifest (modules.<name>.site): its card,
// form, results tiles, figures and tables. A new code-bank module appears here without any site code.

const RUNNING = new Set(["queued", "running"]);

export default function ExtrasTab({ job }: { job: Job }) {
  const [forms, setForms] = useState<Record<string, ExtraForm> | null>(null);
  const [analyses, setAnalyses] = useState<Record<string, ExtraAnalysis | null>>({});
  const [fromFastq, setFromFastq] = useState<FromFastq | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const r = await api.extras(job.id);
      setForms(r.forms);
      setAnalyses(r.analyses);
      setFromFastq(r.from_fastq);
      return r.analyses;
    } catch (e) {
      setError((e as Error).message);
      return null;
    }
  }, [job.id]);

  useEffect(() => {
    let timer: number | undefined;
    let stopped = false;
    const poll = async () => {
      const a = await refresh();
      if (!stopped && a && Object.values(a).some((x) => x && RUNNING.has(x.status))) timer = window.setTimeout(poll, 3000);
    };
    poll();
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [refresh]);

  const started = (a: ExtraAnalysis) => {
    setAnalyses((cur) => ({ ...cur, [a.module]: a }));
    const poll = async () => {
      const x = await api.extra(job.id, a.module).catch(() => null);
      if (x) setAnalyses((cur) => ({ ...cur, [a.module]: x }));
      if (!x || RUNNING.has(x.status)) window.setTimeout(poll, 3000);
    };
    window.setTimeout(poll, 2000);
  };

  if (error) return <Notice kind="fail">{error}</Notice>;
  if (!forms) return <p><span className="spinner" /> Loading…</p>;
  if (!Object.keys(forms).length) {
    return <Notice kind="info">The code bank in use offers no optional analyses on a finished run.</Notice>;
  }
  const s = job.settings;
  return (
    <>
      <p className="muted">
        Splicing (rMATS, SUPPA2, MAJIQ) and isoform analyses of the same comparison (<strong>{s.test_level}</strong> vs <strong>{s.reference_level}</strong>
        {s.covariates.length > 0 && <>, accounting for {s.covariates.join(", ")}</>}), with the code bank's tested modules. When they
        finish, they are added to the report, the PowerPoint, the code download and new chats. Click an event in a table to see it in IGV.
      </p>
      {fromFastq ? (
        <Notice kind="info">Made from FASTQ files on the server ({fromFastq.folder}): every analysis below runs on its own after the
          differential expression, from that job's alignments, rMATS tables and Salmon results. Nothing to upload.</Notice>
      ) : (
        <Notice kind="warning">These analyses need the sequencing reads, and this dataset is a count table. Start from the FASTQ files
          (From FASTQ) and they run with the analysis; or give your own rMATS / Salmon / BAM files under each analysis.</Notice>
      )}
      {Object.values(forms).map((f) => <ModuleCard key={f.module} job={job} form={f} a={analyses[f.module] ?? null} onStarted={started}
        fastq={fromFastq?.modules[f.module] ?? null} />)}
    </>
  );
}

// **bold** in manifest text
function inline(text: string): ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*)/g).map((part, i) =>
    part.startsWith("**") && part.endsWith("**") ? <strong key={i}>{part.slice(2, -2)}</strong> : <span key={i}>{part}</span>);
}

function ModuleCard({ job, form, a, onStarted, fastq }: { job: Job; form: ExtraForm; a: ExtraAnalysis | null;
  onStarted: (a: ExtraAnalysis) => void; fastq: { available: boolean; why?: string } | null }) {
  const initial = Object.fromEntries(form.form.map((f) => [f.name, f.default === undefined || f.default === null ? "" : String(f.default)]));
  const [values, setValues] = useState<Record<string, string>>(initial);
  const [files, setFiles] = useState<Record<string, File[]>>({});
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [showForm, setShowForm] = useState(false);
  const [picks, setPicks] = useState<Record<string, string[]>>({});
  const [picking, setPicking] = useState<string | null>(null);
  const fromFq = !!fastq;               // a FASTQ-made run: the server's files, no uploads
  const missing = !fromFq && form.inputs.some((i) => i.required && !(files[i.name]?.length) && !(picks[i.name]?.length));
  const anyUpload = Object.values(files).some((f) => f.length);

  async function submit(ev: FormEvent) {
    ev.preventDefault();
    setBusy(true); setErr(null);
    try {
      onStarted(fromFq ? await api.startExtraFromFastq(job.id, form.module, values)
        : await api.startExtra(job.id, form.module, files, values, picks));
      setPicks({});
      setShowForm(false);
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  async function fromFastq() {
    setBusy(true); setErr(null);
    try {
      onStarted(await api.startExtraFromFastq(job.id, form.module));
      setShowForm(false);
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  const running = a && RUNNING.has(a.status);
  return (
    <section className="card">
      <div className="row">
        <h2 style={{ margin: 0 }}>{form.title}</h2>
        {a && <Badge status={a.status} />}
        <span className="spacer" />
        {a && !running && !showForm && <button className="secondary" onClick={() => setShowForm(true)}>Run again</button>}
      </div>
      <p className="muted small">{inline(form.description)}</p>
      {!a && !running && fastq && !showForm && (
        fastq.available
          ? <p><button type="button" onClick={fromFastq} disabled={busy}>{busy ? <><span className="spinner" /> Starting…</> : "Run now"}</button>
            <span className="muted small"> with the default settings (or <button type="button" className="link" onClick={() => setShowForm(true)}>change them</button>)</span></p>
          : <Notice kind="warning">Not run: {fastq.why}</Notice>
      )}
      {!a && !running && !fastq && !showForm && (
        <p><button type="button" className="secondary" onClick={() => setShowForm(true)}>Use your own files</button>
          <span className="muted small"> (output of rMATS, Salmon or STAR made elsewhere)</span></p>
      )}
      {err && !showForm && <Notice kind="fail">{err}</Notice>}
      {showForm && !running && (
        <form onSubmit={submit}>
          {fromFq && <p className="muted small">Uses the FASTQ job's files; change the settings and run.</p>}
          {!fromFq && form.inputs.map((i) => (
            <div key={i.name}>
              <div className="field-pick">
                <label className="field">
                  <span>{i.label ?? i.name}</span>
                  <input type="file" multiple={!!i.multiple} accept={(i.accept ?? []).join(",")}
                    onChange={(e) => setFiles((cur) => ({ ...cur, [i.name]: Array.from(e.target.files ?? []) }))} />
                </label>
                <button type="button" className="secondary" onClick={() => setPicking(picking === i.name ? null : i.name)}>
                  {picking === i.name ? "Hide server files" : "Choose on the server"}</button>
              </div>
              {i.help && <small className="field-help">{i.help}</small>}
              {!!picks[i.name]?.length && (
                <div className="picks">
                  {picks[i.name].map((t) => (
                    <span className="pick" key={t} title={t}>{pickLabel(t)}
                      <button type="button" className="link" aria-label="remove"
                        onClick={() => setPicks((cur) => ({ ...cur, [i.name]: cur[i.name].filter((x) => x !== t) }))}>×</button></span>
                  ))}
                </div>
              )}
              {picking === i.name && (
                <ServerPicker mode={i.pick ?? "file"} accept={i.accept ?? []} onClose={() => setPicking(null)}
                  onPick={(ts) => {
                    setPicks((cur) => ({ ...cur, [i.name]: i.pick === "files" ? [...new Set([...(cur[i.name] ?? []), ...ts])] : ts }));
                    setPicking(null);
                  }} />
              )}
            </div>
          ))}
          {form.form.length > 0 && (
            <div className="grid-2">
              {form.form.map((f) => (
                <label className="field" key={f.name}>
                  <span>{f.label ?? f.name}</span>
                  <Field f={f} value={values[f.name] ?? ""} onChange={(v) => setValues((cur) => ({ ...cur, [f.name]: v }))} />
                  {f.help && <small>{f.help}</small>}
                </label>
              ))}
            </div>
          )}
          {err && <Notice kind="fail">{err}</Notice>}
          <div className="row">
            <button type="submit" disabled={busy || missing || (fromFq && !fastq?.available)}>{busy ? <><span className="spinner" /> {anyUpload ? "Uploading…" : "Starting…"}</> : `Run ${form.title.toLowerCase()}`}</button>
            <button type="button" className="link" onClick={() => setShowForm(false)}>Cancel</button>
          </div>
        </form>
      )}
      {a && <AnalysisView jobId={job.id} a={a} />}
    </section>
  );
}

function Field({ f, value, onChange }: { f: ExtraForm["form"][number]; value: string; onChange: (v: string) => void }) {
  if (f.type === "enum" || f.type === "run_group") {
    return (
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        {(f.options ?? []).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    );
  }
  if (f.type === "bool") {
    return <input type="checkbox" checked={value === "true"} onChange={(e) => onChange(e.target.checked ? "true" : "false")} />;
  }
  if (f.type === "number" || f.type === "integer") {
    return <input type="number" step={f.type === "integer" ? 1 : "any"} min={f.min} max={f.max} value={value} onChange={(e) => onChange(e.target.value)} />;
  }
  return <input type="text" value={value} onChange={(e) => onChange(e.target.value)} />;
}

// ---- Results of one analysis ---------------------------------------------------------------------------
function AnalysisView({ jobId, a }: { jobId: string; a: ExtraAnalysis }) {
  if (RUNNING.has(a.status)) {
    return (
      <ul className="check-list" style={{ marginTop: 12 }}>
        {a.steps.map((st) => (
          <li key={st.name}>
            {st.status === "running" ? <span className="spinner" /> : <span className="tool-icon">{st.status === "success" ? "✓" : st.status === "failed" ? "✗" : "·"}</span>}
            {st.description || st.name}
          </li>
        ))}
      </ul>
    );
  }
  if (a.status === "failed" || a.status === "interrupted") return <Notice kind="fail">{a.error ?? "The analysis failed."}</Notice>;
  const warn = (a.validation?.checks ?? []).filter((c) => c.status === "warning");
  return (
    <div style={{ marginTop: 12 }}>
      {a.status === "success_with_errors" && <Notice kind="warning">Finished, but an optional step failed (see the methods text and the download).</Notice>}
      {a.note && <Notice kind="info">{a.note}</Notice>}
      {warn.map((c) => <Notice key={c.id} kind="warning">{c.message}</Notice>)}
      {(a.tiles ?? []).length > 0 && (
        <div className="tiles">
          {a.tiles!.map((t) => (
            <div className="tile" key={t.label}>
              <div className={"value " + (t.style ?? "")}>{typeof t.value === "number" ? fmtNum(t.value, 0) : (t.value ?? "–")}</div>
              <div className="label">{t.label}</div>
            </div>
          ))}
        </div>
      )}
      {(a.headline ?? []).map((h, i) => <p key={i} className="small">{inline(h)}</p>)}
      <FigureCards items={(a.figures ?? []).map((f) => ({ key: f.path, title: f.title, caption: f.caption,
        png: extraFileUrl(jobId, a.module, f.path), download: extraFileUrl(jobId, a.module, f.path, true) }))} />
      {(a.top_tables ?? []).map((t) => <TopTable key={t.title} t={t} jobId={jobId} module={a.module} />)}
      <div className="row" style={{ marginTop: 10 }}>
        <strong>Download:</strong>
        {(a.tables ?? []).map((t) => (
          <a key={t} className="button secondary" href={extraFileUrl(jobId, a.module, t, true)}>{t.split("/").pop()}</a>
        ))}
        <a className="button secondary" href={`/api/runs/${jobId}/extras/${a.module}/download`}>Everything (.zip)</a>
      </div>
      {a.methods_md && (
        <details style={{ marginTop: 10 }}><summary>Methods</summary><Markdown text={a.methods_md} /></details>
      )}
    </div>
  );
}

function cellValue(c: ExtraColumn, r: Record<string, string>): string {
  let raw = c.template ? c.template.replace(/\{(\w+)\}/g, (_, k) => r[k] ?? "") : (r[c.value ?? ""] ?? "");
  if ((raw === "" || raw === "NA") && c.fallback) raw = r[c.fallback] ?? "";
  return raw;
}

function cell(c: ExtraColumn, r: Record<string, string>): { text: string; cls: string } {
  const raw = cellValue(c, r);
  const n = Number(raw);
  let text = raw;
  if (c.format === "num0") text = fmtNum(n, 0);
  else if (c.format === "num2") text = fmtNum(n, 2);
  else if (c.format === "p") text = fmtP(n);
  else if (c.format === "flag") text = ["TRUE", "True", "true"].includes(raw) ? "yes" : "";
  const num = c.format === "num0" || c.format === "num2" || c.format === "p";
  const cls = [num ? "num" : "", c.style === "small" ? "small" : "", c.style === "sign" ? (n > 0 ? "up" : n < 0 ? "down" : "") : ""].join(" ").trim();
  return { text, cls };
}

function TopTable({ t, jobId, module }: { t: NonNullable<ExtraAnalysis["top_tables"]>[number]; jobId: string; module: string }) {
  const navigate = useNavigate();
  const igv = t.rows.some((r) => r._locus);
  const s = useSort(t.rows, (r, label) => { const c = t.columns.find((x) => x.label === label); return c ? cellValue(c, r) : ""; });
  const open = (r: Record<string, string>) =>
    navigate(`/runs/${jobId}/igv?${new URLSearchParams({ module, locus: r._locus, event: r._event ?? "" })}`);
  return (
    <>
      <h3>{t.title}</h3>
      {igv && <p className="muted small" style={{ marginTop: -6 }}>Click an event to see its reads and junctions in IGV.</p>}
      {t.rows.length ? (
        <div className="table-wrap" style={{ maxHeight: 360 }}>
          <table>
            <thead><tr>{t.columns.map((c) => s.th(c.label, c.label, { num: !!c.format && c.format !== "flag", firstDir: c.format === "p" ? "asc" : undefined }))}</tr></thead>
            <tbody>
              {s.sorted.map((r, i) => (
                <tr key={i} className={r._locus ? "clickable" : undefined} title={r._locus ? `Open ${r._locus} in IGV` : undefined}
                  onClick={r._locus ? () => open(r) : undefined}>
                  {t.columns.map((c) => { const x = cell(c, r); return <td key={c.label} className={x.cls}>{x.text}</td>; })}</tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="muted">{t.empty}</p>}
    </>
  );
}
