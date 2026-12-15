import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type ComparisonItem, type Job, type ScJob } from "../api";
import { useOpenCopilot } from "../components/Copilot";
import { Badge, Notice } from "../components/common";
import { fmtTime } from "../format";
import { useSort } from "../components/SortTable";

export default function Runs() {
  const [runs, setRuns] = useState<Job[] | null>(null);
  const [sc, setSc] = useState<ScJob[]>([]);
  const [cmp, setCmp] = useState<ComparisonItem[]>([]);
  const openChat = useOpenCopilot();
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.runs().then(setRuns).catch((e) => setError((e as Error).message));
    api.sc.jobs().then(setSc).catch(() => undefined);
    api.comparisons().then((r) => setCmp(r.comparisons)).catch(() => undefined);
  }, []);

  const b = useSort(runs ?? [], (j, k) => k === "comparison" ? `${j.settings.test_level} vs ${j.settings.reference_level}`
    : k === "covariates" ? j.settings.covariates.join(", ") : (j as unknown as Record<string, unknown>)[k], { key: "created", dir: "desc" });
  const c = useSort(cmp, (x, k) => k === "n" ? x.studies?.length : (x as unknown as Record<string, unknown>)[k], { key: "created", dir: "desc" });
  const s = useSort(sc, (j, k) => k === "n" ? j.samples?.length : k === "ref" ? String(j.config?.annotation_reference ?? "auto")
    : (j as unknown as Record<string, unknown>)[k], { key: "created", dir: "desc" });
  if (error) return <Notice kind="fail">{error}</Notice>;
  if (!runs) return <p><span className="spinner" /> Loading…</p>;
  return (
    <>
      <h1>My analyses</h1>
      {runs.length === 0 && sc.length === 0 && <p className="muted">No analyses yet. <Link to="/">Start one</Link>.</p>}
      {runs.length > 0 && (
        <section className="card">
          <h2>Bulk RNA-seq</h2>
          <div className="table-wrap">
            <table>
              <thead><tr>{b.th("comparison", "Comparison")}{b.th("dataset", "Dataset")}{b.th("covariates", "Accounting for")}{b.th("created", "Started", { firstDir: "desc" })}{b.th("status", "Status")}</tr></thead>
              <tbody>
                {b.sorted.map((j) => (
                  <tr key={j.id}>
                    <td><Link to={`/runs/${j.id}`}>{j.settings.test_level} vs {j.settings.reference_level}</Link></td>
                    <td>{j.dataset}</td>
                    <td>{j.settings.covariates.join(", ") || "–"}</td>
                    <td>{fmtTime(j.created)}</td>
                    <td><Badge status={j.status} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
      {(runs.length >= 2 || cmp.length > 0) && (
        <section className="card">
          <div className="row"><h2 style={{ margin: 0 }}>Comparisons of studies</h2><span className="spacer" />
            <button type="button" className="secondary" onClick={() => openChat("Compare my ")}>Compare studies in the chat</button></div>
          {cmp.length === 0 ? <p className="muted small">None yet. Ask in the chat, for example "Do my two latest studies agree?".</p> : (
            <div className="table-wrap">
              <table>
                <thead><tr>{c.th("title", "Comparison")}{c.th("n", "Studies", { num: true })}{c.th("created", "Started", { firstDir: "desc" })}{c.th("status", "Status")}</tr></thead>
                <tbody>
                  {c.sorted.map((x) => (
                    <tr key={x.id}>
                      <td><Link to={`/compare/${x.id}`}>{x.title}</Link></td>
                      <td>{x.studies?.length ?? "–"}</td>
                      <td>{fmtTime(x.created)}</td>
                      <td><Badge status={x.status} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}
      {sc.length > 0 && (
        <section className="card">
          <h2>Single-cell RNA-seq</h2>
          <div className="table-wrap">
            <table>
              <thead><tr>{s.th("title", "Analysis")}{s.th("n", "Samples", { num: true })}{s.th("ref", "Cell types from")}{s.th("created", "Started", { firstDir: "desc" })}{s.th("status", "Status")}</tr></thead>
              <tbody>
                {s.sorted.map((j) => (
                  <tr key={j.id}>
                    <td><Link to={`/sc/${j.id}`}>{j.title}</Link></td>
                    <td>{j.samples?.length ?? "–"}{(j.config?.covariates as string[] | undefined)?.length ? " (paired)" : ""}</td>
                    <td>{String(j.config?.annotation_reference ?? "auto")}</td>
                    <td>{fmtTime(j.created)}</td>
                    <td><Badge status={j.status} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </>
  );
}
