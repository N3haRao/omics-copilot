import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, type Job, type ScJob } from "../api";
import { Badge, Notice } from "../components/common";
import { fmtTime } from "../format";
import { useSort } from "../components/SortTable";

export default function Runs() {
  const [runs, setRuns] = useState<Job[] | null>(null);
  const [sc, setSc] = useState<ScJob[]>([]);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.runs().then(setRuns).catch((e) => setError((e as Error).message));
    api.sc.jobs().then(setSc).catch(() => undefined);
  }, []);

  const b = useSort(runs ?? [], (j, k) => k === "comparison" ? `${j.settings.test_level} vs ${j.settings.reference_level}`
    : k === "covariates" ? j.settings.covariates.join(", ") : (j as unknown as Record<string, unknown>)[k], { key: "created", dir: "desc" });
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
