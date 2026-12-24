import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { api, type ChatModelId, type CopilotAction, type CopilotStatus } from "../api";

// The chat panel docked on the right of every page ("PoleStarAI"). Each page can plug in its own assistant (the setup
// assistant on setup pages, the results chat on an analysis's page) with `useCopilot`; every other page gets the site
// guide, which answers questions about the site and offers buttons that open the right page or example.
// The user picks the model at the top: the open-weight model on this computer (Ollama) or Claude.

export type DockMessage = {
  role: "user" | "assistant" | "guardrail" | "error";
  text: string;
  files?: string[];
  model?: string | null;
  actions?: CopilotAction[];
  extra?: ReactNode;          // page-specific details under an answer (changes made, questions to check, ...)
};

export type CopilotAdapter = {
  key: string;                // a conversation per page/analysis
  title: string;              // "About this analysis", "Setting up your analysis", ...
  examples: string[];         // shown when the conversation is new
  messages: DockMessage[];
  busy: boolean;
  busyText?: string;
  send: (text: string, model: ChatModelId) => void;
  reset?: () => void;
  render?: (model: ChatModelId) => ReactNode | null;   // the page draws the conversation itself (Claude analysis agent)
  footnote?: string;
  disabled?: string;          // why the chat cannot be used yet (e.g. "Choose your data first")
};

export type ExplainRequest = { title: string; caption?: string; summary: string };
type Registry = {
  register: (a: CopilotAdapter | null) => void;
  open: (prefill?: string) => void;
  ask: (text: string) => void;                 // open the chat and send this message to the page's assistant
  explain: (req: ExplainRequest) => void;       // open the chat and explain a figure from its summary
};
const RegistryCtx = createContext<Registry>({ register: () => undefined, open: () => undefined, ask: () => undefined, explain: () => undefined });

/** Plug a page's assistant into the docked chat (pass null to use the site guide). */
export function useCopilot(adapter: CopilotAdapter | null) {
  const { register } = useContext(RegistryCtx);
  useEffect(() => { register(adapter); });
  useEffect(() => () => register(null), [register]);
}
export function useOpenCopilot() { return useContext(RegistryCtx).open; }
export function useAskCopilot() { return useContext(RegistryCtx).ask; }
/** "Explain" for a figure: opens the chat, which explains the figure in plain words from what it shows. */
export function useExplainFigure() { return useContext(RegistryCtx).explain; }

const LS = { model: "copilot.model", open: "copilot.open", guide: "copilot.guide" };
// "compare this study with the airway one", "do my two studies agree?"
const COMPARE_RE = /\b(compar(e|es|ed|ing|ison)|agree|overlap)\b/i;
// only when the message is about studies or analyses: "compare KO with WT" while setting up groups is not a comparison of studies
const STUDY_RE = /\b(stud(y|ies)|analys[ie]s|runs?|datasets?|experiments?|this one|that one|the (geo|other|latest|earlier) one)\b/i;
const ls = {
  get: (k: string) => { try { return localStorage.getItem(k); } catch { return null; } },
  set: (k: string, v: string) => { try { localStorage.setItem(k, v); } catch { /* private window */ } },
};

const GUIDE_EXAMPLES: Record<string, string[]> = {
  "/": ["Which kind of data should I choose?", "Show me an example analysis", "Do my two latest studies agree?"],
  "/bulk": ["What files do I need?", "Try the airway example for me", "Can I start from FASTQ files?"],
  "/sc": ["What do I need to analyse my 10x data?", "How are cell types decided?", "Open my single-cell analyses"],
  "/runs": ["Open my latest analysis", "Compare my two latest bulk analyses", "What does each analysis show?"],
  "/compare": ["How does comparing studies work?", "Can I compare with a published table?"],
  "/settings": ["How do I get a Claude API key?", "Which assistant should I use?"],
};

export function CopilotProvider({ children }: { children: ReactNode }) {
  const [adapter, setAdapter] = useState<CopilotAdapter | null>(null);
  // open by default on wide screens; on phones (where it is a sheet over the page) it starts closed
  const [open, setOpen] = useState(() => { const v = ls.get(LS.open); return v === null ? window.innerWidth > 700 : v !== "0"; });
  const [prefill, setPrefill] = useState<string | null>(null);
  const [request, setRequest] = useState<DockRequest | null>(null);
  const registry = useMemo<Registry>(() => ({
    register: (a) => setAdapter(a),
    open: (p) => { setOpen(true); ls.set(LS.open, "1"); if (p) setPrefill(p); },
    ask: (text) => { setOpen(true); ls.set(LS.open, "1"); setRequest({ kind: "ask", text, at: Date.now() }); },
    explain: (req) => { setOpen(true); ls.set(LS.open, "1"); setRequest({ kind: "explain", req, at: Date.now() }); },
  }), []);
  useEffect(() => { document.body.classList.toggle("copilot-open", open); }, [open]);
  return (
    <RegistryCtx.Provider value={registry}>
      {children}
      <Dock adapter={adapter} open={open} setOpen={(o) => { setOpen(o); ls.set(LS.open, o ? "1" : "0"); }}
        prefill={prefill} clearPrefill={() => setPrefill(null)} request={request} clearRequest={() => setRequest(null)} />
    </RegistryCtx.Provider>
  );
}

type DockRequest = { kind: "ask"; text: string; at: number } | { kind: "explain"; req: ExplainRequest; at: number };

// ---- The site guide (pages without their own assistant) --------------------------------------------------------
function useGuide(): CopilotAdapter {
  const loc = useLocation();
  const navigate = useNavigate();
  const [messages, setMessages] = useState<DockMessage[]>(() => {
    try { return JSON.parse(ls.get(LS.guide) ?? "[]"); } catch { return []; }
  });
  const [busy, setBusy] = useState(false);
  useEffect(() => { ls.set(LS.guide, JSON.stringify(messages.slice(-30).map(({ extra: _e, ...m }) => m))); }, [messages]);
  const base = "/" + (loc.pathname.split("/")[1] ?? "");
  const send = useCallback(async (text: string, model: ChatModelId) => {
    const next: DockMessage[] = [...messages, { role: "user", text }];
    setMessages(next); setBusy(true);
    try {
      const r = await api.copilot.guide(text, loc.pathname, next.slice(-8).map((m) => ({ role: m.role, text: m.text })), model);
      setMessages([...next, { role: "assistant", text: r.text, actions: r.actions, model: r.model }]);
    } catch (e) {
      setMessages([...next, { role: "error", text: (e as Error).message }]);
    } finally { setBusy(false); }
  }, [messages, loc.pathname]);
  void navigate;
  return {
    key: "guide", title: "Ask anything about the site", examples: GUIDE_EXAMPLES[base] ?? GUIDE_EXAMPLES["/"],
    messages, busy, busyText: "Thinking…", send, reset: () => setMessages([]),
  };
}

// "claude-opus-5-5" -> "Opus 5.5"
const niceClaude = (id?: string) => {
  const [fam, ...v] = (id || "claude").replace(/^claude-/, "").split("-");
  return fam.charAt(0).toUpperCase() + fam.slice(1) + (v.length ? " " + v.join(".") : "");
};

// ---- Model picker ------------------------------------------------------------------------------------------------
function ModelPicker({ model, setModel, status }: { model: ChatModelId; setModel: (m: ChatModelId) => void; status: CopilotStatus | null }) {
  const [menu, setMenu] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!menu) return;
    const off = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setMenu(false); };
    document.addEventListener("mousedown", off);
    return () => document.removeEventListener("mousedown", off);
  }, [menu]);
  const label = (m: ChatModelId) => m === "claude" ? "Claude" : "Ollama";
  const sub = (m: ChatModelId) => m === "claude"
    ? `${niceClaude(status?.claude.model)} · Anthropic API`
    : `${status?.ollama.model || "qwen3:8b"} · on this computer`;
  return (
    <div className="model-picker" ref={ref}>
      <button type="button" className="model-button" onClick={() => setMenu(!menu)} aria-haspopup="listbox" aria-expanded={menu}>
        {label(model)} <span className="chev">▾</span>
      </button>
      {menu && (
        <ul className="model-menu" role="listbox" aria-label="Model for this chat">
          {(["ollama", "claude"] as ChatModelId[]).map((m) => {
            const st = status?.[m];
            const off = st !== undefined && !st.available;
            return (
              <li key={m} role="option" aria-selected={model === m} aria-disabled={off}
                className={`${model === m ? "on" : ""}${off ? " off" : ""}`}
                onClick={() => { if (!off) { setModel(m); setMenu(false); } }}>
                <div className="row" style={{ gap: 6, flexWrap: "nowrap" }}>
                  <strong>{label(m)}</strong>
                  {m === "claude" && (
                    <span className="info-dot" tabIndex={0} aria-label="To use Claude, add your Claude API key in Settings">
                      i<span className="info-tip">To use Claude, add your Claude API key on the <Link to="/settings" onClick={() => setMenu(false)}>Settings</Link> page.
                        Questions and the results they are about are sent to the Anthropic API.</span>
                    </span>
                  )}
                  <span className="spacer" />{model === m && <span aria-hidden>✓</span>}
                </div>
                <div className="muted small">{sub(m)}</div>
                {off && <div className="small" style={{ color: "var(--warn)" }}>
                  {m === "claude" ? <>No API key yet: <Link to="/settings" onClick={() => setMenu(false)}>add it in Settings</Link></> : st?.detail || "Not running"}</div>}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

// ---- The panel ---------------------------------------------------------------------------------------------------
function Dock({ adapter, open, setOpen, prefill, clearPrefill, request, clearRequest }: {
  adapter: CopilotAdapter | null; open: boolean; setOpen: (o: boolean) => void; prefill: string | null; clearPrefill: () => void;
  request: DockRequest | null; clearRequest: () => void;
}) {
  const guide = useGuide();
  const a = adapter ?? guide;
  const navigate = useNavigate();
  const [status, setStatus] = useState<CopilotStatus | null>(null);
  const [model, setModelState] = useState<ChatModelId>(() => (ls.get(LS.model) as ChatModelId) || "ollama");
  const [draft, setDraft] = useState("");
  const [actionBusy, setActionBusy] = useState(false);
  // Comparing studies works from the chat on every page: those messages are kept here, next to the page's own chat
  const [side, setSide] = useState<Record<string, DockMessage[]>>({});
  const [sideBusy, setSideBusy] = useState(false);
  const loc = useLocation();
  const bottom = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const load = () => api.copilot.status().then(setStatus).catch(() => undefined);
    load();
    const t = window.setInterval(load, 60000);
    return () => window.clearInterval(t);
  }, []);
  // if the chosen model is not available, use the other one when it is
  useEffect(() => {
    if (!status) return;
    if (!status[model].available) {
      const other: ChatModelId = model === "claude" ? "ollama" : "claude";
      if (status[other].available) setModelState(other);
    }
  }, [status, model]);
  const setModel = (m: ChatModelId) => { setModelState(m); ls.set(LS.model, m); };
  useEffect(() => { bottom.current?.scrollIntoView({ block: "end" }); }, [a.messages.length, a.busy, open]);
  useEffect(() => { if (prefill) { setDraft(prefill); clearPrefill(); window.setTimeout(() => box.current?.focus(), 50); } }, [prefill, clearPrefill]);

  const send = (text?: string) => {
    const t = (text ?? draft).trim();
    if (!t || a.busy || sideBusy || a.disabled) return;
    setDraft("");
    if (COMPARE_RE.test(t) && STUDY_RE.test(t)) { compare(t); return; }
    a.send(t, model);
  };
  // a message from the page (the home page's box) or a figure to explain
  useEffect(() => {
    if (!request || a.busy || sideBusy) return;
    clearRequest();
    if (request.kind === "ask") { send(request.text); return; }
    explain(request.req);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [request, a.busy, sideBusy]);
  async function explain(req: ExplainRequest) {
    const key = a.key;
    const next: DockMessage[] = [...(side[key] ?? []), { role: "user", text: `Explain this figure: ${req.title}` }];
    setSide((s) => ({ ...s, [key]: next })); setSideBusy(true);
    try {
      const r = await api.copilot.explain({ title: req.title, caption: req.caption ?? "", summary: req.summary, page: loc.pathname, model });
      setSide((s) => ({ ...s, [key]: [...next, { role: "assistant", text: r.text, model: r.model }] }));
    } catch (e) {
      setSide((s) => ({ ...s, [key]: [...next, { role: "error", text: (e as Error).message }] }));
    } finally { setSideBusy(false); }
  }
  async function compare(t: string) {
    const key = a.key;
    const before = side[key] ?? [];
    const next: DockMessage[] = [...before, { role: "user", text: t }];
    setSide((s) => ({ ...s, [key]: next })); setSideBusy(true);
    try {
      const hist = [...a.messages, ...before].slice(-6).map((m) => ({ role: m.role, text: m.text }));
      const r = await api.copilot.compare(t, loc.pathname, hist, model);
      setSide((s) => ({ ...s, [key]: [...next, { role: "assistant", text: r.text, actions: r.actions, model: r.model }] }));
    } catch (e) {
      setSide((s) => ({ ...s, [key]: [...next, { role: "error", text: (e as Error).message }] }));
    } finally { setSideBusy(false); }
  }
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } };

  async function doAction(x: CopilotAction) {
    if (x.action.startsWith("open:")) { navigate(x.action.slice(5)); return; }
    if (x.action.startsWith("compare:")) {
      setActionBusy(true);
      try {
        const c = await api.copilot.compareStart(x.action.slice(8).split(","));
        navigate(`/compare/${c.id}`);
      } catch (e) {
        setSide((s) => ({ ...s, [a.key]: [...(s[a.key] ?? []), { role: "error", text: (e as Error).message }] }));
      } finally { setActionBusy(false); }
      return;
    }
    if (x.action.startsWith("example:")) {
      setActionBusy(true);
      try {
        const up = await api.useExample(x.action.slice(8));
        navigate(`/datasets/${up.id}`, { state: { firstMessage: `This is the ${x.action.slice(8)} example.` } });
      } finally { setActionBusy(false); }
    }
  }

  if (!open) {
    return (
      <button type="button" className="copilot-tab" onClick={() => setOpen(true)} aria-label="Open the chat">
        <span aria-hidden>✦</span> Ask PoleStarAI
      </button>
    );
  }
  const custom = a.render?.(model);
  const extra = side[a.key] ?? [];
  const fresh = a.messages.filter((m) => m.role === "user").length === 0 && extra.length === 0;
  return (
    <aside className="copilot" aria-label="Chat with PoleStarAI">
      <header className="copilot-head">
        <span className="copilot-brand"><span aria-hidden>✦</span> PoleStarAI</span>
        <ModelPicker model={model} setModel={setModel} status={status} />
        <span className="spacer" />
        {a.reset && !custom && <button type="button" className="icon-btn" title="New conversation" onClick={a.reset} disabled={a.busy}>↺</button>}
        <button type="button" className="icon-btn" title="Hide the chat" onClick={() => setOpen(false)}>»</button>
      </header>
      <div className="copilot-context">{a.title}</div>
      {custom ?? (
        <>
          <div className="copilot-log">
            {fresh && (
              <div className="copilot-hello">
                <p><strong>Hi! I can help you {a.key === "guide" ? "find your way around and get started" : "with this page"}.</strong></p>
                <p className="muted small" style={{ margin: "0 0 6px" }}>Try asking:</p>
                <div className="copilot-examples">
                  {a.examples.slice(0, 3).map((x) => <button key={x} type="button" className="example" onClick={() => send(x)} disabled={!!a.disabled || a.busy}>{x}</button>)}
                </div>
              </div>
            )}
            {a.messages.map((m, i) => <Bubble key={i} m={m} onAction={doAction} busy={actionBusy} />)}
            {extra.map((m, i) => <Bubble key={`side${i}`} m={m} onAction={doAction} busy={actionBusy} />)}
            {a.busy && <div className="bubble assistant muted"><span className="spinner" /> {a.busyText ?? "Reading the results…"}</div>}
            {sideBusy && <div className="bubble assistant muted"><span className="spinner" /> Thinking…</div>}
            <div ref={bottom} />
          </div>
          {a.disabled && <p className="copilot-disabled small">{a.disabled}</p>}
          <div className="copilot-input">
            <textarea ref={box} rows={2} value={draft} onChange={(e) => setDraft(e.target.value)} onKeyDown={onKey}
              placeholder={a.disabled ? "" : "Ask a question… (Enter to send)"} disabled={!!a.disabled} aria-label="Message" />
            <button type="button" onClick={() => send()} disabled={!draft.trim() || a.busy || sideBusy || !!a.disabled} aria-label="Send">➤</button>
          </div>
          <p className="copilot-foot muted">{a.footnote ?? (model === "claude"
            ? "Claude (Anthropic API). Answers come from this site's results; check important numbers in the tabs."
            : "Runs on this computer: nothing leaves it. Answers come from this site's results.")}</p>
        </>
      )}
    </aside>
  );
}

function Bubble({ m, onAction, busy }: { m: DockMessage; onAction: (a: CopilotAction) => void; busy: boolean }) {
  if (m.role === "user") return <div className="bubble user">{m.text}</div>;
  if (m.role === "guardrail") return <div className="bubble guardrail"><span aria-hidden>⚠</span> {m.text}</div>;
  if (m.role === "error") return <div className="bubble error">{m.text}</div>;
  return (
    <div className="bubble assistant">
      <div className="md"><ReactMarkdown remarkPlugins={[remarkGfm]}>{m.text}</ReactMarkdown></div>
      {m.extra}
      {(m.actions?.length ?? 0) > 0 && (
        <div className="bubble-actions">{m.actions!.map((x) => <button key={x.action} type="button" className="secondary small-btn" disabled={busy} onClick={() => onAction(x)}>{x.label}</button>)}</div>
      )}
      {(m.files?.length || m.model) && (
        <p className="bubble-meta">{m.model ? (m.model.startsWith("claude") ? `Claude ${niceClaude(m.model.replace(/^claude:/, ""))}` : m.model.replace(/^ollama:/, "")) : ""}
          {m.files?.length ? `${m.model ? " · " : ""}from ${m.files.join(", ")}` : ""}</p>
      )}
    </div>
  );
}
