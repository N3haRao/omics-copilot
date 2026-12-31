import { useEffect, useState } from "react";
import { api, type AiAnalysis } from "../api";
import { Badge, Markdown } from "./common";

/** The extra analyses the scientist approved in the design review, written and run by an AI model after the standard
 * run. Each shows what was asked and why, the summary, findings and caveats, the figures and tables, and every step
 * with its code. Kept apart from the code bank's results and labelled as such. */
export default function AiAnalyses({ jobId }: { jobId: string }) {
  const [data, setData] = useState<{ analyses: AiAnalysis[]; model_choice: string } | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let t: number | undefined;
    const load = () => api.msi.ai(jobId).then((d) => {
      setData(d);
      if (d.analyses.some((a) => ["queued", "running"].includes(a.status))) t = window.setTimeout(load, 5000);
    }).catch((e) => setErr((e as Error).message));
    load();
    return () => window.clearTimeout(t);
  }, [jobId]);

  async function rerun(aid: string) {
    try { setData(await api.msi.aiRun(jobId, aid)); window.setTimeout(() => api.msi.ai(jobId).then(setData), 3000); }
    catch (e) { setErr((e as Error).message); }
  }

  if (err) return <p className="error">{err}</p>;
  if (!data) return <p><span className="spinner" /> Loading…</p>;
  return (
    <>
      <div className="notice-inline" style={{ marginBottom: 12 }}>
        <strong>Written by AI, not by the lab's tested code bank.</strong> These analyses were proposed in the design review and
        approved by you. They are exploratory: check the code and the caveats before using a result.{" "}
        Model: {data.model_choice === "claude" ? "Claude (results sent to Anthropic)" : "local, on this server"}.
      </div>
      {data.analyses.length === 0 && <p className="muted">No extra analyses were approved for this run.</p>}
      {data.analyses.map((a) => <One key={a.id} jobId={jobId} a={a} onRerun={() => rerun(a.id)} />)}
    </>
  );
}

function One({ jobId, a, onRerun }: { jobId: string; a: AiAnalysis; onRerun: () => void }) {
  const figs = (a.files ?? []).filter((f) => /\.(png|jpe?g|svg)$/i.test(f));
  const tables = (a.files ?? []).filter((f) => !figs.includes(f));
  const busy = ["queued", "running"].includes(a.status);
  return (
    <section className="card">
      <div className="row" style={{ gap: 10, alignItems: "center" }}>
        <h2 style={{ margin: 0 }}>{a.title}</h2>
        <Badge status={a.status === "done" ? "success" : a.status === "not started" ? "queued" : a.status} />
        {!busy && <button type="button" className="link small" onClick={onRerun}>{a.status === "not started" ? "run" : "run again"}</button>}
      </div>
      {a.why && <p className="small"><strong>Why:</strong> {a.why}</p>}
      {a.plan && <p className="small muted"><strong>Plan:</strong> {a.plan}</p>}
      {busy && <p><span className="spinner" /> {a.status === "queued" ? "Waiting to start…" : `Working (step ${a.steps?.length ?? 0})…`}</p>}
      {a.error && <p className="error">{a.error}</p>}
      {a.summary && <><h3>Summary</h3><Markdown text={a.summary} /></>}
      {!!a.findings?.length && <><h3>Findings</h3><ul>{a.findings.map((f, i) => <li key={i}>{f}</li>)}</ul></>}
      {!!a.caveats?.length && <><h3>Caveats</h3><ul>{a.caveats.map((f, i) => <li key={i}>{f}</li>)}</ul></>}
      {figs.map((f) => (
        <figure key={f} style={{ margin: "10px 0" }}>
          <img src={api.msi.aiFileUrl(jobId, a.id, f)} alt={f} style={{ maxWidth: "100%" }} />
          <figcaption className="small muted">{f.replace(/^outputs\//, "")}</figcaption>
        </figure>))}
      {tables.length > 0 && (
        <p className="small">Tables: {tables.map((f, i) => <span key={f}>{i > 0 && ", "}
          <a href={api.msi.aiFileUrl(jobId, a.id, f, true)}>{f.replace(/^outputs\//, "")}</a></span>)}</p>)}
      {!!a.steps?.length && (
        <details>
          <summary className="small">How it was done: {a.steps.length} steps{a.model ? ` (${a.model.replace(/^ollama:/, "")})` : ""}</summary>
          <ol className="small">
            {a.steps.map((s) => (
              <li key={s.n} style={{ marginBottom: 8 }}>
                <strong>{s.action === "run_python" ? "Ran code" : s.action === "read_file" ? "Read a file" : s.action === "list_files" ? "Looked at the files" : "Finished"}</strong>
                {s.description ? `: ${s.description}` : ""}{s.ok === false ? " (failed)" : ""}
                {s.thought && <div className="muted">{s.thought}</div>}
                {s.code && <details><summary>code</summary><pre className="code">{s.code}</pre></details>}
                {s.result && s.action !== "finish" && <details><summary>output</summary><pre className="code">{s.result}</pre></details>}
              </li>))}
          </ol>
        </details>)}
    </section>
  );
}
