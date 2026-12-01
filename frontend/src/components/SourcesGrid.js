import { Link2, Link2Off } from "lucide-react";
import { GROUPS } from "@/lib/api";

const kindLabel = { faq: "FAQ", tech_note: "Tech Note", ticket_solution: "Past ticket", url: "Web page", document: "Document" };

const Entry = ({ e }) => (
  <li className="flex items-start gap-2 text-[13px]" data-testid={`source-entry-${e.source_id}`}>
    <span className="mt-0.5 rounded bg-[#1e222e] px-1.5 py-px font-mono text-[10px] text-muted-foreground">{kindLabel[e.kind] || e.kind}</span>
    <span className="min-w-0">
      <span className="text-foreground/90">{e.title || "Untitled"}</span>
      {e.solution_ticket && <span className="ml-1 font-mono text-[11px] text-violet-300">#{e.solution_ticket}</span>}
      {e.linked && <Link2 className="ml-1 inline h-3 w-3 text-amber-300" title="Linked to this ticket by an agent" />}
      {e.url && <a href={e.url} target="_blank" rel="noreferrer" className="block truncate font-mono text-[10.5px] text-cyan-400/80 hover:underline">{e.url}</a>}
    </span>
  </li>
);

export const SourcesGrid = ({ sources }) => (
  <section className="panel rise p-4" style={{ animationDelay: "120ms" }} data-testid="sources-panel">
    <div className="eyebrow mb-1">Sources considered</div>
    <p className="mb-3 text-[11px] text-muted-foreground">Entries sent to the model in each group, in priority order. Retrieved for the model, not verified citations.</p>
    <div className="grid gap-3 md:grid-cols-2">
      {GROUPS.map((g, i) => (
        <div key={g.key} className={`rounded-md border p-3 ${g.tone}`} data-testid={g.testid}>
          <div className="mb-2 text-[11px] font-bold uppercase tracking-[0.14em]">{i + 1}. {g.label} <span className="font-mono text-muted-foreground">· {sources[g.key]?.length || 0}</span></div>
          {sources[g.key]?.length ? <ul className="space-y-1.5">{sources[g.key].map((e) => <Entry key={e.source_id} e={e} />)}</ul>
            : <p className="text-xs text-muted-foreground">Nothing relevant found</p>}
        </div>
      ))}
    </div>
    <div className="mt-3 rounded-md border border-dashed border-zinc-700 bg-zinc-900/60 p-3" data-testid="excluded-sources-container">
      <div className="mb-2 flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-[0.14em] text-zinc-400"><Link2Off className="h-3.5 w-3.5" />Linked entries excluded (not relevant to this ticket)</div>
      {sources.linked_not_sent?.length ? (
        <div className="flex flex-wrap gap-1.5">
          {sources.linked_not_sent.map((e) => (
            <span key={e.source_id} className="rounded border border-zinc-700 px-2 py-0.5 text-xs text-zinc-400 line-through" data-testid={`excluded-entry-${e.source_id}`}>{e.title}</span>
          ))}
        </div>
      ) : <p className="text-xs text-zinc-500">None</p>}
    </div>
  </section>
);
