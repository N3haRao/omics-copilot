import { useState } from "react";
import type { DesignReview as Review, ExtraAnalysis, MsiSetup } from "../api";

/** The design review: facts (from code), recommendations (each a named change to the run's settings), and extra
 * analyses the AI proposes beyond the code bank. Nothing changes until the scientist ticks and applies. */
export default function DesignReview({ review, setup, onApply, onClose }: {
  review: Review; setup: MsiSetup;
  onApply: (next: Partial<MsiSetup>, applied: string[]) => void; onClose: () => void;
}) {
  const [tick, setTick] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(review.recommendations.filter((r) => r.kind !== "info").map((r) => [r.id, r.default])));
  const fromRev = review.recommendations.find((r) => r.id === "bregma")?.changes.bregma;
  const [bregma, setBregma] = useState<[string, string]>(() => {
    const b = fromRev ?? setup.bregma;
    return b ? [String(b[0]), String(b[1])] : ["", ""];
  });
  const [extra, setExtra] = useState<ExtraAnalysis[]>(review.extra_analyses);
  const [model, setModel] = useState<"local" | "claude">(setup.ai_model ?? "local");

  function apply() {
    const next: Partial<MsiSetup> = {};
    const applied: string[] = [];
    for (const r of review.recommendations) {
      if (r.kind === "info" || !tick[r.id]) continue;
      if (r.id === "bregma") {
        const a = Number(bregma[0]), b = Number(bregma[1]);
        if (bregma[0] === "" || bregma[1] === "" || !Number.isFinite(a) || !Number.isFinite(b)) continue;
        next.bregma = [a, b]; next.plane = "coronal";
        applied.push(`${r.title}: ${a} to ${b} mm`);
        continue;
      }
      Object.assign(next, r.changes);
      applied.push(r.title);
    }
    const chosen = extra.filter((x) => x.approved);
    next.extra_analyses = extra;
    next.ai_model = model;
    next.design_review = { summary: review.summary, applied: [...applied, ...chosen.map((x) => `AI analysis: ${x.title}`)] };
    onApply(next, applied);
  }

  return (
    <section className="card design-review" aria-label="Design review">
      <h2 style={{ marginTop: 0 }}>Design review</h2>
      <p>{review.summary}</p>
      {review.note && <p className="muted small">{review.note}</p>}
      <details>
        <summary className="small">What PoleStarAI counted ({review.facts.length})</summary>
        <ul className="small">{review.facts.map((f, i) => <li key={i}>{f}</li>)}</ul>
      </details>

      {review.recommendations.length > 0 && <>
        <h3>Recommended for the standard analysis</h3>
        <p className="muted small" style={{ marginTop: 0 }}>Each is a setting of the lab's tested code bank. Tick the ones to use.</p>
        <ul className="plain-list">
          {review.recommendations.map((r) => (
            <li key={r.id} style={{ marginBottom: 10 }}>
              {r.kind === "info"
                ? <strong>ⓘ {r.title}</strong>
                : <label><input type="checkbox" checked={!!tick[r.id]} onChange={(e) => setTick({ ...tick, [r.id]: e.target.checked })} />{" "}
                  <strong>{r.title}</strong></label>}
              <div className="small" style={{ marginLeft: 24 }}>{r.why}</div>
              {r.id === "bregma" && (
                <div className="row small" style={{ marginLeft: 24, gap: 6, marginTop: 4 }}>
                  from <input type="number" step={0.1} value={bregma[0]} style={{ width: 80 }} aria-label="Bregma from (mm)"
                    onChange={(e) => { setBregma([e.target.value, bregma[1]]); setTick({ ...tick, bregma: true }); }} />
                  to <input type="number" step={0.1} value={bregma[1]} style={{ width: 80 }} aria-label="Bregma to (mm)"
                    onChange={(e) => { setBregma([bregma[0], e.target.value]); setTick({ ...tick, bregma: true }); }} /> mm
                </div>)}
            </li>))}
        </ul>
      </>}

      <h3>Extra analyses by AI <span className="muted small">(in addition to the standard analysis)</span></h3>
      {extra.length === 0
        ? <p className="muted small">The assistant did not suggest any for this study.</p>
        : <>
          <p className="muted small" style={{ marginTop: 0 }}>These are not part of the tested code bank. Ticked ones are written and run
            by an AI model after the standard run, and shown in their own tab with the code, the reasoning and caveats.</p>
          <ul className="plain-list">
            {extra.map((x, i) => (
              <li key={x.id} style={{ marginBottom: 10 }}>
                <label><input type="checkbox" checked={x.approved}
                  onChange={(e) => setExtra(extra.map((y, j) => j === i ? { ...y, approved: e.target.checked } : y))} />{" "}
                  <strong>{x.title}</strong></label>
                <div className="small" style={{ marginLeft: 24 }}>{x.why}</div>
                <div className="small muted" style={{ marginLeft: 24 }}>Plan: {x.plan}</div>
              </li>))}
          </ul>
          {extra.some((x) => x.approved) && (
            <div className="row small" style={{ gap: 14, flexWrap: "wrap" }}>
              <span>Model for the extra analyses:</span>
              <label><input type="radio" checked={model === "local"} onChange={() => setModel("local")} /> Local (on this server)</label>
              <label><input type="radio" checked={model === "claude"} onChange={() => setModel("claude")} /> Claude</label>
              {model === "claude" && <span className="notice-inline">With Claude, the run's result tables and summaries are sent to
                Anthropic. Unpublished data: use the local model.</span>}
            </div>)}
        </>}

      <div className="row" style={{ gap: 10, marginTop: 12 }}>
        <button type="button" onClick={apply}>Use the ticked choices</button>
        <button type="button" className="secondary" onClick={onClose}>Close without changes</button>
      </div>
    </section>
  );
}
