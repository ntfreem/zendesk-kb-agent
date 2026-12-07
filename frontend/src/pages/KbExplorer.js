import { useEffect, useState } from "react";
import { Search } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { api, errorText, GROUPS } from "@/lib/api";
import { toast } from "sonner";
import { WarningsBanner } from "@/components/WarningsBanner";

const Stat = ({ label, value, testid }) => (
  <div className="panel p-3" data-testid={testid}>
    <div className="eyebrow">{label}</div>
    <div className="mt-1 font-mono text-xl">{value ?? "—"}</div>
  </div>
);

const SearchTester = ({ instance }) => {
  const [q, setQ] = useState("");
  const [res, setRes] = useState(null);
  const go = () => q.trim() && api.search({ instance_id: instance, query: q }).then(setRes).catch((e) => toast.error(errorText(e)));
  return (
    <section className="panel p-4" data-testid="kb-search-tester">
      <div className="eyebrow mb-2">Search tester (same retrieval as the agent)</div>
      <div className="flex gap-2">
        <Input value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === "Enter" && go()} placeholder="e.g. NIGHT transfer to exchange not received"
          className="h-9 border-[#282d3d] bg-[#0c0e12]" data-testid="kb-search-query-input" />
        <Button onClick={go} className="h-9 bg-blue-600 hover:bg-blue-700" data-testid="kb-search-run-button"><Search className="mr-1 h-4 w-4" />Search</Button>
      </div>
      {res?.warnings?.length > 0 && <div className="mt-3"><WarningsBanner warnings={res.warnings} testid="kb-search-warnings" /></div>}
      {res && (
        <div className="mt-3 grid gap-3 md:grid-cols-2" data-testid="kb-search-results">
          {GROUPS.map((g) => (
            <div key={g.key} className={`rounded-md border p-3 ${g.tone}`} data-testid={`kb-search-group-${g.key}`}>
              <div className="mb-1 text-[11px] font-bold uppercase tracking-[0.14em]">{g.label} · {res.groups[g.key].entries.length} sent · {res.groups[g.key].candidates} matching part{res.groups[g.key].candidates === 1 ? "" : "s"}</div>
              {res.groups[g.key].entries.map((e) => <div key={e.source_id} className="text-[13px] text-foreground/90">{e.title}</div>)}
              {!res.groups[g.key].entries.length && <div className="text-xs text-muted-foreground">No match</div>}
            </div>
          ))}
        </div>
      )}
    </section>
  );
};

export default function KbExplorer({ health }) {
  const [instance, setInstance] = useState(process.env.REACT_APP_DEFAULT_INSTANCE_ID || "demo");
  const [status, setStatus] = useState(null);
  const [entries, setEntries] = useState([]);
  const [q, setQ] = useState("");
  const [group, setGroup] = useState("");

  useEffect(() => { api.kbStatus(instance).then(setStatus).catch((e) => toast.error(errorText(e))); }, [instance]);
  useEffect(() => {
    const t = setTimeout(() => api.kbEntries({ instance_id: instance, q, group }).then(setEntries).catch((e) => { setEntries([]); toast.error(`Couldn't load KB entries: ${errorText(e)}`); }), 250);
    return () => clearTimeout(t);
  }, [instance, q, group]);

  const c = status?.counts || {};
  return (
    <div className="space-y-4" data-testid="kb-explorer-page">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <div className="eyebrow">Knowledge base</div>
          <h1 className="text-2xl font-bold tracking-tight sm:text-3xl">KB status and entries</h1>
          <p className="mt-1 text-sm text-muted-foreground">Read-only view of BridgeBot's knowledge_sources_index / knowledge_chunks. Embeddings: <span className="font-mono">{health?.embedder?.model}</span> · min similarity <span className="font-mono">{health?.min_similarity}</span></p>
        </div>
        <div className="flex items-center gap-2">
          <span className="eyebrow">instance_id</span>
          <Input value={instance} onChange={(e) => setInstance(e.target.value)} className="h-9 w-44 border-[#282d3d] bg-[#0c0e12] font-mono" data-testid="kb-instance-input" />
        </div>
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-7">
        {GROUPS.map((g, i) => <Stat key={g.key} label={`${i + 1}. ${g.label}`} value={c[g.key]} testid={`kb-count-${g.key}`} />)}
        <Stat label="Parts" value={c.parts} testid="kb-count-parts" />
        <Stat label="Embedded parts" value={c.embedded_parts} testid="kb-count-embedded" />
        <Stat label="BM25 mode" value={status?.bm25_mode} testid="kb-bm25-mode" />
      </div>
      <SearchTester instance={instance} />
      <section className="panel p-4">
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Filter by title or content" className="h-9 max-w-sm border-[#282d3d] bg-[#0c0e12]" data-testid="kb-entry-search-input" />
          {[{ key: "", label: "All" }, ...GROUPS].map((g) => (
            <Button key={g.key || "all"} size="sm" variant="outline" onClick={() => setGroup(g.key)} data-testid={`kb-filter-${g.key || "all"}`}
              className={`h-8 border-[#282d3d] text-xs ${group === g.key ? "bg-[#1e222e] text-foreground" : "bg-transparent text-muted-foreground"}`}>{g.label}</Button>
          ))}
        </div>
        <div className="overflow-auto scroll-thin">
          <table className="w-full text-sm" data-testid="kb-entries-table">
            <thead><tr className="text-left text-[11px] uppercase tracking-[0.12em] text-muted-foreground"><th className="py-2">Title</th><th>Kind</th><th>ID</th><th>Parts</th><th>Priority</th><th>Active</th></tr></thead>
            <tbody>
              {entries.map((e) => (
                <tr key={e.source_id} className="border-t border-[#202534] align-top" data-testid={`kb-entry-row-${e.source_id}`}>
                  <td className="py-2 pr-4"><div className="text-foreground/90">{e.title}</div><div className="line-clamp-2 max-w-xl text-xs text-muted-foreground">{e.preview}</div></td>
                  <td className="pr-3 font-mono text-xs">{e.kind}{e.solution_ticket ? ` #${e.solution_ticket}` : ""}</td>
                  <td className="pr-3 font-mono text-[11px] text-muted-foreground">{e.source_id}</td>
                  <td className="font-mono text-xs">{e.parts}</td><td className="font-mono text-xs">{e.priority}</td>
                  <td className={`font-mono text-xs ${e.is_active ? "text-emerald-400" : "text-zinc-500"}`}>{e.is_active ? "yes" : "no"}</td>
                </tr>
              ))}
              {!entries.length && <tr><td colSpan={6} className="py-6 text-center text-sm text-muted-foreground" data-testid="kb-entries-empty">No entries for this instance</td></tr>}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
