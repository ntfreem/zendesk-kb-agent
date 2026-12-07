import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { toast } from "sonner";
import { Play, Loader2, Layers, Search, GitBranch, FileText, AlertOctagon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { api, errorText } from "@/lib/api";
import { TicketInput } from "@/components/TicketInput";
import { RequestSettings } from "@/components/RequestSettings";
import { clientComments } from "@/components/ThreadPreview";
import { jumpToComment } from "@/components/RefBadges";
import { Understanding } from "@/components/Understanding";
import { SummaryCard, SolutionCard } from "@/components/SummarySolution";
import { SourcesGrid } from "@/components/SourcesGrid";
import { DebugTabs } from "@/components/DebugTabs";
import { WarningsBanner } from "@/components/WarningsBanner";

const STAGES = [
  { label: "Reading the thread in order", icon: Layers },
  { label: "Separating resolved, current and unverified", icon: GitBranch },
  { label: "Searching 4 KB groups", icon: Search },
  { label: "Writing summary and suggested solution", icon: FileText },
];

const Stepper = ({ stage }) => (
  <section className="panel p-6" data-testid="analysis-progress">
    <div className="eyebrow mb-4">Running analysis</div>
    <ol className="space-y-3">
      {STAGES.map(({ label, icon: Icon }, i) => (
        <li key={label} className={`flex items-center gap-3 text-sm transition-opacity ${i <= stage ? "opacity-100" : "opacity-35"}`}>
          {i === stage ? <Loader2 className="h-4 w-4 animate-spin text-blue-400" /> : <Icon className={`h-4 w-4 ${i < stage ? "text-emerald-400" : "text-muted-foreground"}`} />}
          {label}
        </li>
      ))}
    </ol>
  </section>
);

const Empty = ({ onSample }) => (
  <section className="panel flex flex-col items-start gap-4 p-8" data-testid="results-empty-state">
    <div className="eyebrow">Pipeline</div>
    <div className="flex flex-wrap items-center gap-2 font-mono text-[12px] text-muted-foreground">
      {["full thread", "one ticket account", "summary", "KB search (4 groups)", "suggested solution | Needs agent review"].map((s, i, a) => (
        <span key={s} className="flex items-center gap-2"><span className="rounded border border-[#282d3d] bg-[#12151c] px-2 py-1 text-foreground/85">{s}</span>{i < a.length - 1 && <span className="text-blue-400">→</span>}</span>
      ))}
    </div>
    <p className="max-w-xl text-sm text-muted-foreground">Paste a ticket in BridgeBot's shape or a single query, pick a model, and run it against the knowledge base. Both outputs come from the same understanding of the full ticket.</p>
    <Button onClick={onSample} data-testid="load-sample-ticket-button" className="bg-blue-600 hover:bg-blue-700">Load the NIGHT/ADA sample</Button>
  </section>
);

export default function Operator({ health }) {
  const [params] = useSearchParams();
  const [samples, setSamples] = useState([]);
  const [tab, setTab] = useState("json");
  const [ticketJson, setTicketJson] = useState("");
  const [query, setQuery] = useState("");
  const [s, setS] = useState({ instance_id: process.env.REACT_APP_DEFAULT_INSTANCE_ID || "demo", model: "claude-sonnet-5-5", linked: "", chunk_chars: 16000, persona: "", bot_name: "",
    custom_instructions: "", summary_instructions: "", dry_run: false, api_key: sessionStorage.getItem("anthropic_api_key") || "" });
  const set = (patch) => setS((p) => ({ ...p, ...patch }));
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [stage, setStage] = useState(0);

  const [instanceWarnings, setInstanceWarnings] = useState([]);
  useEffect(() => { api.samples().then(setSamples).catch(() => {}); }, []);
  useEffect(() => {
    const t = setTimeout(() => api.health(s.instance_id.trim()).then((h) => setInstanceWarnings(h.warnings || [])).catch(() => {}), 400);
    return () => clearTimeout(t);
  }, [s.instance_id]);
  useEffect(() => { if (health?.default_model) set({ model: health.default_model }); }, [health?.default_model]);
  useEffect(() => { sessionStorage.setItem("anthropic_api_key", s.api_key); }, [s.api_key]);

  const parsed = useMemo(() => {
    if (!ticketJson.trim()) return { ticket: null, err: "" };
    try { return { ticket: JSON.parse(ticketJson), err: "" }; } catch (e) { return { ticket: null, err: `Invalid JSON: ${e.message}` }; }
  }, [ticketJson]);
  const comments = useMemo(() => (result?.debug?.comments || clientComments(parsed.ticket)), [result, parsed.ticket]);

  const loadSample = useCallback((sm) => {
    setTicketJson(JSON.stringify(sm.ticket, null, 2));
    set({ linked: (sm.linked_source_ids || []).join(", "), chunk_chars: sm.chunk_chars || 16000 });
    setTab("json"); setResult(null); setError("");
    toast.success(`Loaded sample: ${sm.label}`);
  }, []);

  useEffect(() => {
    const id = params.get("run");
    if (!id) return;
    api.run(id).then((r) => {
      const req = r.request;
      if (req.ticket) { setTicketJson(JSON.stringify(req.ticket, null, 2)); setTab("json"); } else { setQuery(req.query || ""); setTab("query"); }
      set({ instance_id: req.instance_id, model: req.model || "claude-sonnet-5-5", linked: (req.linked_source_ids || []).join(", "),
        chunk_chars: req.chunk_chars || 16000, persona: req.persona || "", bot_name: req.bot_name || "",
        custom_instructions: req.custom_instructions || "", summary_instructions: req.summary_instructions || "" });
      setResult(r.result); setError(r.error || "");
    }).catch((e) => toast.error(errorText(e)));
  }, [params]);

  const run = async () => {
    const useQuery = tab === "query";
    if (!useQuery && parsed.err) return toast.error(parsed.err);
    if (useQuery ? !query.trim() : !parsed.ticket) return toast.error(useQuery ? "Enter a query" : "Paste or load a ticket first");
    setLoading(true); setError(""); setResult(null); setStage(0);
    const timer = setInterval(() => setStage((x) => Math.min(x + 1, STAGES.length - 1)), 6000);
    const body = { instance_id: s.instance_id, model: s.model, persona: s.persona, bot_name: s.bot_name,
      custom_instructions: s.custom_instructions, summary_instructions: s.summary_instructions,
      linked_source_ids: s.linked.split(",").map((x) => x.trim()).filter(Boolean),
      chunk_chars: Number(s.chunk_chars) || undefined, dry_run: s.dry_run, ...(s.api_key ? { api_key: s.api_key } : {}),
      ...(useQuery ? { query } : { ticket: parsed.ticket }) };
    const t0 = performance.now();
    try {
      const r = await api.analyze(body);
      setResult(r);
      toast.success(`Analysis completed in ${((performance.now() - t0) / 1000).toFixed(1)}s${r.saved ? "" : " (not saved)"}`);
    } catch (e) {
      setError(errorText(e));
      toast.error(errorText(e));
      window.scrollTo({ top: 0, behavior: "smooth" });
    } finally { clearInterval(timer); setLoading(false); }
  };

  const onJump = (ref) => { setTab("thread"); setTimeout(() => jumpToComment(ref), 80); };

  return (
    <div className="flex flex-col gap-4 lg:flex-row">
      <div className="flex w-full flex-col gap-4 lg:w-[42%] lg:sticky lg:top-[72px] lg:self-start">
        <TicketInput tab={tab} setTab={setTab} ticketJson={ticketJson} setTicketJson={setTicketJson} query={query} setQuery={setQuery}
          comments={comments} jsonError={parsed.err} samples={samples} onLoadSample={loadSample} />
        <RequestSettings s={s} set={set} models={health?.models || ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]} />
        <Button onClick={run} disabled={loading} data-testid="run-analysis-button"
          className="h-11 bg-blue-600 font-display text-[15px] font-semibold tracking-tight transition-transform hover:bg-blue-700 active:scale-[0.99]">
          {loading ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Play className="mr-2 h-4 w-4" />}
          {loading ? "Analyzing…" : `Run analysis · ${tab === "query" ? "query" : "ticket"}`}
        </Button>
      </div>
      <div className="flex w-full flex-col gap-4 lg:w-[58%]">
        {error && (
          <div className="flex items-start gap-2 rounded-md border border-rose-600/40 bg-rose-950/40 p-3 text-sm text-rose-200" data-testid="analysis-error-alert">
            <AlertOctagon className="mt-0.5 h-4 w-4 shrink-0" />{error}
          </div>
        )}
        {loading && <Stepper stage={stage} />}
        {!result && instanceWarnings.length > 0 && <WarningsBanner warnings={instanceWarnings} testid="instance-warnings-banner" />}
        {!loading && !result && !error && <Empty onSample={() => samples[0] && loadSample(samples[0])} />}
        {result && (
          <>
            <WarningsBanner warnings={result.warnings} provenance={result.provenance} dryRun={result.dry_run} saved={result.saved} />
            <div className="grid gap-4 xl:grid-cols-2">
              <SummaryCard summary={result.summary} />
              <SolutionCard solution={result.solution} />
            </div>
            <Understanding u={result.understanding} onJump={onJump} />
            <SourcesGrid sources={result.sources} />
            <DebugTabs result={result} />
          </>
        )}
      </div>
    </div>
  );
}
