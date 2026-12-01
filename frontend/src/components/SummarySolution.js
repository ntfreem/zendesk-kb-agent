import { Copy, ShieldAlert, ShieldCheck, FileText } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";

const copy = (text, what) => navigator.clipboard.writeText(text).then(() => toast.success(`${what} copied to clipboard`)).catch(() => toast.error("Copy failed"));

const CardHead = ({ eyebrow, title, icon: Icon, action }) => (
  <div className="mb-3 flex items-start justify-between gap-2">
    <div className="flex items-center gap-2.5">
      <Icon className="h-4 w-4 text-muted-foreground" />
      <div><div className="eyebrow">{eyebrow}</div><h2 className="text-base font-semibold">{title}</h2></div>
    </div>
    {action}
  </div>
);

export const SummaryCard = ({ summary }) => (
  <section className="panel rise p-4" data-testid="summary-panel">
    <CardHead eyebrow="Output 1" title="Ticket summary" icon={FileText}
      action={<Button size="sm" variant="ghost" className="h-7 text-xs" onClick={() => copy(summary, "Summary")} data-testid="copy-summary-button"><Copy className="mr-1 h-3.5 w-3.5" />Copy</Button>} />
    <div className="whitespace-pre-wrap text-sm leading-relaxed text-foreground/90" data-testid="summary-content-text">{summary}</div>
  </section>
);

export const SolutionCard = ({ solution }) => {
  const review = solution.status !== "supported";
  return (
    <section className="panel rise p-4" style={{ animationDelay: "60ms" }} data-testid="solution-panel">
      <CardHead eyebrow="Output 2" title="Suggested solution" icon={review ? ShieldAlert : ShieldCheck}
        action={!review && <Button size="sm" variant="ghost" className="h-7 text-xs" onClick={() => copy(solution.draft, "Draft")} data-testid="copy-solution-button"><Copy className="mr-1 h-3.5 w-3.5" />Copy</Button>} />
      {review ? (
        <div className="rounded-md border border-rose-600/40 bg-rose-950/40 p-4 text-rose-200" data-testid="needs-agent-review-alert">
          <div className="font-display text-lg font-semibold" data-testid="solution-draft-text">{solution.draft}</div>
          <p className="mt-1 text-sm text-rose-200/80" data-testid="solution-reason-text">{solution.reason}</p>
        </div>
      ) : (
        <>
          <div className="mb-2 inline-flex items-center gap-1.5 rounded border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-[11px] text-emerald-300" data-testid="solution-status-badge">
            <ShieldCheck className="h-3 w-3" />Supported by KB evidence
          </div>
          <div className="whitespace-pre-wrap text-sm leading-relaxed text-foreground/90" data-testid="solution-draft-text">{solution.draft}</div>
          {solution.id_check && (
            <div className={`mt-3 inline-flex items-center gap-1.5 rounded border px-2 py-0.5 text-[11px] ${solution.id_check.retried ? "border-amber-500/30 bg-amber-500/10 text-amber-300" : "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"}`} data-testid="id-check-badge">
              ID check: {solution.id_check.passed ? "passed" : "failed"}{solution.id_check.retried ? ` · redrafted${solution.id_check.removed ? `, ${solution.id_check.removed} sentence(s) removed` : ""}` : " · never asks for supplied IDs"}
            </div>
          )}
          {solution.reason && <p className="mt-3 border-t border-[#202534] pt-2 text-xs text-muted-foreground" data-testid="solution-reason-text">{solution.reason}</p>}
        </>
      )}
    </section>
  );
};
