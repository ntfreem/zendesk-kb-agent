import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, errorText } from "@/lib/api";
import { toast } from "sonner";

const statusTone = (r) => r.error ? "border-rose-500/30 text-rose-300" : r.solution_status === "supported"
  ? "border-emerald-500/30 text-emerald-300" : "border-amber-500/30 text-amber-300";

export default function Runs() {
  const [runs, setRuns] = useState(null);
  useEffect(() => { api.runs().then(setRuns).catch((e) => { setRuns([]); toast.error(errorText(e)); }); }, []);
  return (
    <div className="space-y-4" data-testid="runs-page">
      <div>
        <div className="eyebrow">Audit log</div>
        <h1 className="text-2xl font-bold tracking-tight sm:text-3xl">Run history</h1>
        <p className="mt-1 text-sm text-muted-foreground">Every analysis is stored in the agent's own <span className="font-mono">ticket_agent_runs</span> table (API keys are never stored).</p>
      </div>
      <section className="panel overflow-auto p-4 scroll-thin">
        <table className="w-full text-sm" data-testid="runs-table">
          <thead><tr className="text-left text-[11px] uppercase tracking-[0.12em] text-muted-foreground"><th className="py-2">When</th><th>Ticket</th><th>Subject / query</th><th>Instance</th><th>Model</th><th>Result</th><th>ms</th><th /></tr></thead>
          <tbody>
            {(runs || []).map((r) => (
              <tr key={r.id} className="border-t border-[#202534]" data-testid={`run-row-${r.id}`}>
                <td className="py-2 pr-3 font-mono text-[11px] text-muted-foreground">{new Date(r.created_at).toLocaleString()}</td>
                <td className="pr-3 font-mono text-xs">{r.ticket_id || "—"}</td>
                <td className="max-w-md truncate pr-3">{r.subject}</td>
                <td className="pr-3 font-mono text-xs">{r.instance_id}</td>
                <td className="pr-3 font-mono text-xs">{r.model}</td>
                <td className="pr-3"><span className={`rounded border px-1.5 py-px font-mono text-[11px] ${statusTone(r)}`} title={r.error || ""}>{r.error ? "error" : r.solution_status}</span></td>
                <td className="pr-3 font-mono text-xs">{r.duration_ms ?? "—"}</td>
                <td><Link to={`/?run=${r.id}`} className="text-xs text-blue-400 hover:underline" data-testid={`open-run-${r.id}`}>Open</Link></td>
              </tr>
            ))}
            {runs && !runs.length && <tr><td colSpan={8} className="py-6 text-center text-muted-foreground" data-testid="runs-empty">No runs yet</td></tr>}
          </tbody>
        </table>
      </section>
    </div>
  );
}
