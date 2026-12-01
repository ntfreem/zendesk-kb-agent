import { AlertTriangle, BadgeCheck, FlaskConical } from "lucide-react";

export const WarningsBanner = ({ warnings = [], provenance, dryRun, saved, testid = "warnings-banner" }) => {
  const calls = provenance?.llm?.calls || [];
  const db = provenance?.database;
  return (
    <section className="space-y-2" data-testid={testid}>
      {dryRun && (
        <div className="flex items-center gap-2 rounded-md border border-blue-500/30 bg-blue-500/10 px-3 py-2 text-sm text-blue-200" data-testid="dry-run-notice">
          <FlaskConical className="h-4 w-4" />Test mode: {saved === false ? "nothing was written to the database (no run log)." : "this run will not be saved."}
        </div>
      )}
      {warnings.length > 0 ? (
        <div className="rounded-md border border-amber-500/40 bg-amber-500/[0.08] p-3" data-testid="degraded-warnings">
          <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-[0.14em] text-amber-400">
            <AlertTriangle className="h-3.5 w-3.5" />Not running on real data or at full capability · {warnings.length}
          </div>
          <ul className="space-y-1">
            {warnings.map((w) => (
              <li key={w.code} className="text-[13px] text-amber-100/90" data-testid={`warning-${w.code}`}>
                <span className="mr-1.5 rounded bg-amber-500/15 px-1.5 py-px font-mono text-[10.5px] text-amber-300">{w.code}</span>{w.message}
              </li>
            ))}
          </ul>
        </div>
      ) : provenance && (
        <div className="flex items-center gap-2 rounded-md border border-emerald-500/30 bg-emerald-500/[0.07] px-3 py-2 text-sm text-emerald-200" data-testid="no-warnings-notice">
          <BadgeCheck className="h-4 w-4" />No degradation: ParadeDB BM25 and vector search on your knowledge base.
        </div>
      )}
      {provenance && (
        <div className="flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11px] text-muted-foreground" data-testid="provenance-strip">
          <span data-testid="provenance-llm">claude: {calls.length} real API call{calls.length === 1 ? "" : "s"} · model {calls[0]?.response_model || "—"} · key from {provenance.llm.key_source}</span>
          {db && <span data-testid="provenance-db">db: {db.host}/{db.database} · bm25 {db.bm25_mode} · vector {db.vector_search ? db.embedder : "off"}</span>}
        </div>
      )}
    </section>
  );
};
