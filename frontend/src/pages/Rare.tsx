import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, type ChatModelId, type RareFile, type RareJob, type RareRow, type RareSetup, type RareSpec, type RareStatus, type ScMessage } from "../api";
import { useCopilot, useOpenCopilot, type DockMessage } from "../components/Copilot";
import { Badge, Notice } from "../components/common";
import ServerPicker, { pickLabel } from "../components/ServerPicker";
import { fmtTime } from "../format";

// Rare-disease start page. Chat-first: choose the folder with the counts and other files (or the example), then tell
// PoleStarAI who the patient is, the family and the suspected genes; it fills in the sample roles, which are checked as
// they change. The analysis is the rare/ module of the RNA-seq code bank (OUTRIDER, FRASER 2, one-copy expression).

const EXAMPLES = [
  "Sample P17 is the patient; P17_M and P17_F are the mother and father. We suspect a mitochondrial disease: TIMMDC1, NDUFS4 or ACAD9.",
  "The patients are 65937 and 66623 (unrelated). Everyone else is the reference cohort.",
  "Our patient is ID 1042, a girl with a muscle disease; her affected brother is 1043.",
];
const ROLE_LABEL: Record<string, string> = { proband: "patient (proband)", affected: "affected relative", parent: "parent", sibling: "unaffected sibling", control: "cohort" };
const KIND_LABEL: Record<string, string> = {
  counts_file: "Gene counts (expression outliers)", junction_counts_file: "Junction counts (splicing outliers)",
  site_counts_file: "Splice-site counts (splicing outliers)", gtf_file: "Gene annotation (GTF)", sample_sheet: "Sample sheet",
};
const CHANGE_LABEL: Record<string, string> = { roles: "who is who", candidate_genes: "the gene panel", title: "the name" };

type Folder = { folder?: string; server?: string; label: string; files: RareFile[]; pick: Record<string, string> };

export default function Rare() {
  const navigate = useNavigate();
  const openChat = useOpenCopilot();
  const [status, setStatus] = useState<RareStatus | null>(null);
  const [jobs, setJobs] = useState<RareJob[]>([]);
  const [folder, setFolder] = useState<Folder | null>(null);
  const [setup, setSetup] = useState<RareSetup>({ rows: [] });
  const [messages, setMessages] = useState<ScMessage[]>([]);
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [check, setCheck] = useState<{ ok: boolean; lines: { status: string; text: string }[] } | null>(null);
  const [showCohort, setShowCohort] = useState(false);
  const [geneText, setGeneText] = useState("");
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => {
    api.rare.status().then(setStatus).catch((e) => setErr((e as Error).message));
    api.rare.jobs().then(setJobs).catch(() => undefined);
  }, []);
  useEffect(() => { setGeneText((setup.candidate_genes ?? []).join(", ")); }, [setup.candidate_genes]);

  const spec = (): RareSpec => ({ ...setup, folder: folder?.folder, server: folder?.server, folder_label: folder?.label,
    files: folder?.files ?? [], pick: folder?.pick ?? {}, transcript: messages,
    description: setup.description || messages.filter((m) => m.role === "user").map((m) => m.text).join("\n\n") });

  useEffect(() => {
    if (!folder) { setCheck(null); return; }
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => { api.rare.check(spec()).then(setCheck).catch(() => undefined); }, 350);
    return () => window.clearTimeout(timer.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [folder, setup]);

  async function chooseFolder(token: string) {
    setBusy("inspect"); setErr(null);
    try {
      const f = await api.rare.inspect(token);
      setFolder({ server: token, label: pickLabel(token), files: f.files, pick: f.pick });
      setSetup({ rows: f.rows });
      const found = Object.keys(f.pick).map((k) => KIND_LABEL[k]?.split(" (")[0].toLowerCase()).filter(Boolean);
      const per = ["allele_counts", "vcf", "bam"].map((k) => [k, f.files.filter((x) => x.kind === k).length] as const).filter(([, n]) => n);
      const pro = f.rows.filter((r) => r.role === "proband" || r.role === "affected").map((r) => r.sample_id);
      setMessages([{ role: "assistant", text: `I found ${f.rows.length} samples, ${found.join(", ")}`
        + (per.length ? `, and per-sample files (${per.map(([k, n]) => `${n} ${k === "allele_counts" ? "allele count" : k.toUpperCase()}`).join(", ")})` : "") + ". "
        + (pro.length ? `The sample sheet names the patient${pro.length > 1 ? "s" : ""}: ${pro.join(", ")}. Tell me if anything should change, and which genes you suspect.`
          : "Who is the patient? Tell me their sample ID, any relatives in the data, and the genes you suspect (if any).") }]);
      openChat();
    } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  }

  async function tryExample() {
    setBusy("example"); setErr(null);
    try {
      const ex = await api.rare.example();
      setFolder({ folder: ex.folder, label: ex.folder_label, files: ex.files, pick: ex.pick });
      setSetup({ rows: ex.rows, candidate_genes: ex.candidate_genes, title: ex.title, description: ex.description, min_cohort: ex.min_cohort });
      setMessages([{ role: "assistant", text: `${ex.description} I filled in the setup below. Press **Start the analysis**, or ask me anything about it first.` }]);
      openChat();
    } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  }

  async function send(text: string, model: ChatModelId) {
    if (!folder) return;
    const msgs: ScMessage[] = [...messages, { role: "user", text }];
    setMessages(msgs); setBusy("assist"); setErr(null);
    try {
      const r = await api.rare.assist(spec(), msgs, model);
      setSetup((cur) => ({ ...cur, ...r.setup }));
      const what = r.changes.length ? `\n\n_Filled in: ${r.changes.map((c) => CHANGE_LABEL[c] ?? c).join(", ")}._` : "";
      setMessages([...msgs, { role: "assistant", text: r.answer + what }]);
    } catch (e) {
      setMessages([...msgs, { role: "guardrail", text: (e as Error).message }]);
    } finally { setBusy(null); }
  }

  async function start() {
    setBusy("start"); setErr(null);
    try { const j = await api.rare.start(spec()); navigate(`/rare/${j.id}`); } catch (e) { setErr((e as Error).message); setBusy(null); }
  }

  useCopilot({
    key: "rare-setup", title: folder ? "Setting up your rare-disease analysis" : "Rare disease (RNA)",
    examples: folder ? EXAMPLES : ["What files do I need?", "How many samples do I need in the cohort?", "Try the example for me"],
    messages: messages.map((m): DockMessage => ({ role: m.role === "guardrail" ? "error" : m.role, text: m.text })),
    busy: busy === "assist", busyText: "Filling in the setup…",
    send: (text, model) => {
      if (!folder) {
        if (/example/i.test(text)) { tryExample(); return; }
        setMessages((cur) => [...cur, { role: "user", text }, { role: "assistant", text:
          "First choose the folder on the server with your files (button on the left), or try the example. You need gene counts "
          + "(genes x samples) for the patient and a reference cohort of the same tissue and protocol, ideally 50 or more samples; "
          + "junction counts (or BAM files) add splicing, allele counts add one-copy expression, and the patient's VCF adds the variants near each gene." }]);
        return;
      }
      send(text, model);
    },
    reset: () => setMessages([]),
    footnote: "PoleStarAI fills in who is the patient, the family and the gene panel; you can change any of it on the page. The analysis itself is the lab's tested code bank.",
  });

  const kinds = useMemo(() => {
    const out: Record<string, RareFile[]> = {};
    for (const f of folder?.files ?? []) if (KIND_LABEL[f.kind]) (out[f.kind] = out[f.kind] ?? []).push(f);
    return out;
  }, [folder]);
  const rowsShown = useMemo(() => {
    const idx = setup.rows.map((_, i) => i);
    const key = (i: number) => (setup.rows[i].role === "control" && !setup.rows[i].family_id ? 1 : 0);
    const sorted = [...idx].sort((a, b) => key(a) - key(b));
    return showCohort ? sorted : sorted.filter((i) => key(i) === 0);
  }, [setup.rows, showCohort]);
  const nCohort = setup.rows.filter((r) => r.role === "control" && !r.family_id).length;
  const setRow = (i: number, patch: Partial<RareRow>) => setSetup((s) => ({ ...s, rows: s.rows.map((r, j) => (j === i ? { ...r, ...patch } : r)) }));
  const setPick = (k: string, v: string) => setFolder((f) => f && ({ ...f, pick: { ...f.pick, [k]: v } }));

  return (
    <>
      <h1>Rare disease (RNA)</h1>
      <p className="muted" style={{ maxWidth: 820 }}>
        Find what is abnormal in a patient's RNA. Each patient is compared with a reference cohort of other people's RNA of the
        same tissue and protocol: genes expressed far too low or too high, abnormal splicing, and genes expressed from one copy
        only. The lab's code bank then ranks candidate genes for each patient, with the rare variants of their genome nearby.
        The result is a list to review, not a diagnosis.
      </p>
      {status && !status.available && <Notice kind="warning">{status.why}</Notice>}
      {err && <Notice kind="fail">{err}</Notice>}

      <section className="card">
        <h2>1. Your data</h2>
        <p className="muted small" style={{ marginTop: 0 }}>A folder on the server with a gene counts table (genes x samples) for the patient(s) and a reference
          cohort, and optionally a GTF, junction counts or BAM files (splicing), allele counts (one-copy expression), VCFs and a sample sheet.</p>
        <div className="hero-actions">
          <button type="button" onClick={() => setPicking(true)} disabled={busy !== null || !status?.available}>Choose the folder on the server</button>
          <button type="button" className="secondary" onClick={tryExample} disabled={busy !== null || !status?.available}>
            {busy === "example" ? <><span className="spinner" /> Preparing the example…</> : "Try the example (real patients, Kremer et al. 2017)"}</button>
          {busy === "inspect" && <span className="muted small"><span className="spinner" /> Reading the files…</span>}
        </div>
        {picking && <ServerPicker mode="folder" accept={[]} help="Open the folder that holds the counts table and the other files, then press Use this folder." onClose={() => setPicking(false)} onPick={(t) => { setPicking(false); if (t[0]) chooseFolder(t[0]); }} />}
        {folder && (
          <div style={{ marginTop: 12 }}>
            <p className="small" style={{ margin: "0 0 6px" }}><strong>{folder.label}</strong> <span className="muted">· {folder.files.length} files</span></p>
            <div className="table-wrap">
              <table className="setup-grid">
                <thead><tr><th>Used for</th><th>File</th></tr></thead>
                <tbody>{Object.keys(KIND_LABEL).filter((k) => kinds[k]).map((k) => (
                  <tr key={k}><td>{KIND_LABEL[k]}</td>
                    <td><select value={folder.pick[k] ?? ""} onChange={(e) => setPick(k, e.target.value)} aria-label={KIND_LABEL[k]}>
                      <option value="">(not used)</option>{kinds[k].map((f) => <option key={f.rel} value={f.rel}>{f.rel} ({f.size_mb} MB)</option>)}</select></td></tr>))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </section>

      <section className="card chat-hint">
        <h2 style={{ marginTop: 0 }}>2. Tell PoleStarAI about the patient</h2>
        {folder ? (
          <>
            <p style={{ marginTop: 0 }}>In the chat on the right, in your own words: which sample is the patient, any relatives in the data, and the genes you
              suspect. PoleStarAI fills in step 3; you can also change anything there yourself.</p>
            <div className="copilot-examples">
              {EXAMPLES.slice(0, 2).map((x) => <button key={x} type="button" className="example" onClick={() => openChat(x)}>{x}</button>)}
            </div>
          </>
        ) : <p className="muted" style={{ margin: 0 }}>Choose your folder first (step 1), or try the example. You can ask questions in the chat at any time.</p>}
      </section>

      {folder && (
        <section className="card">
          <h2>3. Check and start</h2>
          <div className="table-wrap">
            <table className="setup-grid">
              <thead><tr><th>Sample</th><th>Role</th><th>Family</th><th>Sex</th><th>Allele counts</th><th>VCF</th></tr></thead>
              <tbody>
                {rowsShown.map((i) => { const r = setup.rows[i]; return (
                  <tr key={r.sample_id}>
                    <td>{r.sample_id}</td>
                    <td><select value={r.role} onChange={(e) => setRow(i, { role: e.target.value })} aria-label={`Role of ${r.sample_id}`}>
                      {(status?.roles ?? Object.keys(ROLE_LABEL)).map((x) => <option key={x} value={x}>{ROLE_LABEL[x] ?? x}</option>)}</select></td>
                    <td><input type="text" value={r.family_id ?? ""} placeholder="e.g. F1" onChange={(e) => setRow(i, { family_id: e.target.value })} aria-label={`Family of ${r.sample_id}`} /></td>
                    <td><select value={r.sex ?? ""} onChange={(e) => setRow(i, { sex: e.target.value })} aria-label={`Sex of ${r.sample_id}`}>
                      <option value="">not given</option><option value="female">female</option><option value="male">male</option></select></td>
                    <td className="small">{r.allele_counts ? "✓" : ""}</td><td className="small">{r.vcf ? "✓" : ""}</td>
                  </tr>); })}
                {!rowsShown.length && <tr><td colSpan={6} className="muted small">No patient yet: tell PoleStarAI who it is, or show the cohort and set a role.</td></tr>}
              </tbody>
            </table>
          </div>
          {nCohort > 0 && <button type="button" className="link small" onClick={() => setShowCohort((v) => !v)}>
            {showCohort ? "Hide the reference cohort" : `Show the reference cohort (${nCohort} samples)`}</button>}
          <div className="row" style={{ flexWrap: "wrap", gap: 12, marginTop: 12 }}>
            <label className="field" style={{ flex: "1 1 320px" }}><span>Gene panel (suspected genes, optional)</span>
              <input type="text" value={geneText} placeholder="e.g. TIMMDC1, NDUFS4" onChange={(e) => setGeneText(e.target.value)}
                onBlur={() => setSetup((s) => ({ ...s, candidate_genes: Array.from(new Set(geneText.split(/[\s,;]+/).map((g) => g.trim().toUpperCase()).filter(Boolean))) }))} /></label>
            <label className="field"><span>Name (optional)</span>
              <input type="text" value={setup.title ?? ""} onChange={(e) => setSetup({ ...setup, title: e.target.value })} /></label>
          </div>
          {check && (
            <ul className="check-list" style={{ marginTop: 12 }}>
              {check.lines.map((l, i) => <li key={i}><Badge status={l.status === "warn" ? "warning" : l.status} label={l.status === "pass" ? "ok" : l.status === "warn" ? "note" : "fix"} /><span>{l.text}</span></li>)}
            </ul>
          )}
          <div className="row" style={{ marginTop: 12, gap: 10 }}>
            <button onClick={start} disabled={busy !== null || !check?.ok}>
              {busy === "start" ? <><span className="spinner" /> Starting…</> : "Start the analysis"}</button>
            {!check?.ok && <span className="muted small">Fix the points marked "fix" (or ask PoleStarAI to), then start.</span>}
          </div>
        </section>
      )}

      {jobs.length > 0 && (
        <section className="card">
          <h2>Your rare-disease analyses</h2>
          <ul className="check-list">
            {jobs.map((j) => (
              <li key={j.id}><Badge status={j.status} /><Link to={`/rare/${j.id}`}>{j.title}</Link>
                <span className="muted small">{j.probands?.length} patient{j.probands?.length === 1 ? "" : "s"}, {j.n_samples} samples · {fmtTime(j.created)}</span></li>))}
          </ul>
        </section>
      )}
    </>
  );
}
