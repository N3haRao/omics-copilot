import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type DataType } from "../api";
import { Notice } from "../components/common";

// The start page: choose the kind of data. Each kind has its own workspace (start page with the setup assistant,
// runs, results) built on its own code bank module.

const ICONS: Record<string, string> = { bulk: "🧪", scrna: "🔬", cutrun: "🧬", atac: "🔓" };

export default function OmicsHome() {
  const [types, setTypes] = useState<DataType[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api.dataTypes().then(setTypes).catch((e) => setErr((e as Error).message)); }, []);

  return (
    <>
      <h1>What kind of data do you have?</h1>
      <p className="muted">
        Choose the kind of sequencing. Each has its own start page, where you describe your experiment to the setup assistant and
        give it your files. The analysis itself is always the lab's tested code bank: the assistant sets it up and explains the
        results, it never changes the methods.
      </p>
      {err && <Notice kind="fail">{err}</Notice>}
      {!types && !err && <p className="muted"><span className="spinner" /> Loading…</p>}
      <div className="type-cards">
        {types?.map((t) => {
          const body = (
            <>
              <div className="type-icon" aria-hidden>{ICONS[t.id] ?? "📊"}</div>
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
