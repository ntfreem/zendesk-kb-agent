import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

const Pre = ({ children, testid }) => (
  <pre data-testid={testid} className="max-h-[520px] overflow-auto whitespace-pre-wrap break-words rounded-md border border-[#202534] bg-[#0c0e12] p-3 font-mono text-[11.5px] leading-relaxed text-foreground/85 scroll-thin">{children}</pre>
);
const j = (x) => JSON.stringify(x, null, 2);
const num = (v, d = 3) => (v == null ? "—" : Number(v).toFixed(d));

const Prompt = ({ p, testid }) => (
  <div className="space-y-2" data-testid={testid}>
    <div className="eyebrow">System</div><Pre>{p.system}</Pre>
    <div className="eyebrow">User</div><Pre>{p.user}</Pre>
  </div>
);

const KbScores = ({ search }) => (
  <div className="space-y-3">
    {Object.entries(search.groups).map(([g, v]) => (
      <div key={g}>
        <div className="eyebrow mb-1">{g} · {v.candidates} candidates</div>
        {v.ranked.length ? (
          <table className="w-full font-mono text-[11px]">
            <thead className="text-muted-foreground"><tr className="text-left"><th className="py-1 font-medium">part</th><th>bm25</th><th>sim</th><th>rrf</th><th>score</th><th>flags</th></tr></thead>
            <tbody>{v.ranked.map((r) => (
              <tr key={r.part_id} className="border-t border-[#202534]">
                <td className="py-1 pr-2 text-foreground/90">{r.title} <span className="text-muted-foreground">{r.parts > 1 ? `(${r.part}/${r.parts})` : ""}</span></td>
                <td>{num(r.bm25)}</td><td>{num(r.similarity)}</td><td>{num(r.rrf, 4)}</td><td>{num(r.score, 4)}</td>
                <td className="text-amber-300">{[r.linked && "linked", r.boosted && "boosted", r.priority && `p${r.priority}`].filter(Boolean).join(" ")}</td>
              </tr>))}</tbody>
          </table>
        ) : <p className="text-xs text-muted-foreground">No candidates</p>}
      </div>
    ))}
  </div>
);

export const DebugTabs = ({ result }) => {
  const d = result.debug;
  return (
    <section className="panel rise p-4" style={{ animationDelay: "160ms" }} data-testid="debug-panel">
      <div className="mb-2 flex flex-wrap items-center gap-x-4 gap-y-1">
        <div className="eyebrow">Debug · what was used</div>
        <span className="font-mono text-[11px] text-muted-foreground" data-testid="debug-telemetry">
          model {result.model} · passes {d.understanding_passes.length}{d.chunked ? " (chunked)" : ""} · tokens in {d.usage.input_tokens.toLocaleString()} / out {d.usage.output_tokens.toLocaleString()} · {d.timings_ms.total} ms · bm25 {d.kb_search.bm25_mode}
        </span>
      </div>
      <Tabs defaultValue="summary-input">
        <TabsList className="flex h-auto flex-wrap justify-start bg-[#12151c]">
          <TabsTrigger value="summary-input" data-testid="debug-tab-summary-input">Summary input</TabsTrigger>
          <TabsTrigger value="kb-query" data-testid="debug-tab-kb-query">KB query & scores</TabsTrigger>
          <TabsTrigger value="final-prompt" data-testid="debug-tab-final-prompt">Final prompt</TabsTrigger>
          <TabsTrigger value="id-check" data-testid="debug-tab-id-check">ID check</TabsTrigger>
          <TabsTrigger value="passes" data-testid="debug-tab-passes">Reading passes</TabsTrigger>
          <TabsTrigger value="summary-prompt" data-testid="debug-tab-summary-prompt">Summary prompt</TabsTrigger>
          <TabsTrigger value="history" data-testid="debug-tab-full-history">Full history</TabsTrigger>
          <TabsTrigger value="raw" data-testid="debug-tab-raw-json">Raw JSON</TabsTrigger>
        </TabsList>
        <TabsContent value="summary-input"><Pre testid="debug-summary-input">{j(d.summary_input)}</Pre></TabsContent>
        <TabsContent value="kb-query" className="space-y-3">
          <div className="rounded-md border border-blue-500/30 bg-blue-500/5 p-3 font-mono text-[12px] text-blue-200" data-testid="debug-kb-query">{d.kb_query || "(empty: no open issue)"}</div>
          <KbScores search={d.kb_search} />
        </TabsContent>
        <TabsContent value="final-prompt">
          <p className="mb-2 text-xs text-muted-foreground" data-testid="debug-final-prompt-sent">{d.draft_prompt.sent ? "Sent to the model." : "Not sent: the agent stopped with Needs agent review before calling the model."}</p>
          <Prompt p={d.draft_prompt} testid="debug-final-prompt" />
        </TabsContent>
        <TabsContent value="id-check"><Pre testid="debug-id-check">{d.draft_prompt.id_check ? j(d.draft_prompt.id_check) : "Not run: no draft was generated."}</Pre></TabsContent>
        <TabsContent value="passes" className="space-y-4">
          {d.understanding_passes.map((p) => (
            <div key={p.chunk} data-testid={`debug-pass-${p.chunk}`}>
              <div className="mb-1 font-mono text-[11px] text-amber-300">Pass {p.chunk}/{p.of} · {p.chars} chars · refs {p.refs[0]}…{p.refs[p.refs.length - 1]} · {p.ms} ms</div>
              <Prompt p={p} />
              <div className="eyebrow mt-2">Model output for this pass (classified list, converted to the account in code)</div><Pre>{j(p.output)}</Pre>
            </div>
          ))}
        </TabsContent>
        <TabsContent value="summary-prompt"><Prompt p={d.summary_prompt} testid="debug-summary-prompt" /></TabsContent>
        <TabsContent value="history"><Pre testid="debug-full-history">{d.thread_text}</Pre></TabsContent>
        <TabsContent value="raw"><Pre testid="debug-raw-json">{j(result)}</Pre></TabsContent>
      </Tabs>
    </section>
  );
};
