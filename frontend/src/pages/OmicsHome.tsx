import { useEffect, useState, type KeyboardEvent } from "react";
import { Link } from "react-router-dom";
import { api, type DataType } from "../api";
import { Notice } from "../components/common";
import { useAskCopilot } from "../components/Copilot";

const STARTERS = [
  "I have RNA-seq counts from treated and untreated cells",
  "I have MALDI imaging of mouse brain sections, wild type and knockout",
  "I have 10x single-cell data from 6 donors",
  "Which genes look abnormal in my patient's RNA-seq?",
  "I have bisulfite sequencing of neurons and glia: how different is mCA?",
  "Show me an example analysis",
  "Do my two latest studies agree?",
];

// The start page: choose the kind of data. Each kind has its own workspace (start page with the setup assistant,
// runs, results) built on its own code bank module.

export default function OmicsHome() {
  const [types, setTypes] = useState<DataType[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api.dataTypes().then(setTypes).catch((e) => setErr((e as Error).message)); }, []);
  const ask = useAskCopilot();
  const [draft, setDraft] = useState("");
  const send = (t: string) => { const x = t.trim(); if (x) { ask(x); setDraft(""); } };
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(draft); } };

  return (
    <>
      <section className="home-ask">
        <h1>What would you like to do?</h1>
        <p className="muted">Tell PoleStarAI about your data or your question, in your own words. It takes you to the right place and
          helps you set up the analysis; the analysis itself is always the lab's tested code bank.</p>
        <div className="home-ask-box">
          <textarea rows={2} value={draft} onChange={(e) => setDraft(e.target.value)} onKeyDown={onKey} aria-label="Ask PoleStarAI"
            placeholder="e.g. I have RNA-seq from mouse liver, knockout vs wild type, and want to know which pathways change" />
          <button type="button" onClick={() => send(draft)} disabled={!draft.trim()}>Ask PoleStarAI</button>
        </div>
        <div className="home-starters">
          {STARTERS.map((s) => <button key={s} type="button" className="example" onClick={() => send(s)}>{s}</button>)}
        </div>
      </section>
      <h2 className="home-or">Or choose the kind of data</h2>
      {err && <Notice kind="fail">{err}</Notice>}
      {!types && !err && <p className="muted"><span className="spinner" /> Loading…</p>}
      <div className="type-cards">
        {types?.map((t) => {
          const body = (
            <>
              <h2>{t.title}</h2>
              <p className="muted small">{t.description}</p>
              <div className="type-foot small">
                {t.status === "ready" && <span className="badge pass">ready</span>}
                {t.status === "coming" && <span className="badge">coming</span>}
                {t.status === "not_installed" && <span className="badge warning">not installed on this server</span>}
                {typeof t.runs === "number" && t.runs > 0 && <span className="muted">{t.runs} analys{t.runs === 1 ? "is" : "es"}</span>}
              </div>
              {t.status === "not_installed" && t.why && <p className="muted small" style={{ marginBottom: 0 }}>{t.why}</p>}
            </>
          );
          return t.path && t.status !== "coming"
            ? <Link key={t.id} to={t.path} className="card type-card">{body}</Link>
            : <div key={t.id} className="card type-card disabled" aria-disabled>{body}</div>;
        })}
      </div>
    </>
  );
}
