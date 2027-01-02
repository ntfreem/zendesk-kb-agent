import { CheckCircle2, CircleDot, HelpCircle, KeyRound, GitMerge, AlertTriangle, ListChecks, Users, Target, SearchX, ShieldAlert } from "lucide-react";
import { RefBadges } from "@/components/RefBadges";

const Block = ({ title, icon: Icon, tone, children, testid, count }) => (
  <div className="rounded-md border border-[#202534] bg-[#12151c] p-3" data-testid={testid}>
    <div className={`mb-2 flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-[0.14em] ${tone}`}>
      <Icon className="h-3.5 w-3.5" />{title}{count != null && <span className="font-mono text-muted-foreground">· {count}</span>}
    </div>
    {children}
  </div>
);

const Items = ({ items, render, empty = "None" }) => items?.length
  ? <ul className="space-y-1.5">{items.map((it, i) => <li key={i} className="text-[13px] leading-relaxed text-foreground/90">{render(it)}</li>)}</ul>
  : <p className="text-xs text-muted-foreground">{empty}</p>;

// Spec 069: who said it, where and when, and how far it is checked. Added by the agent; absent on older runs.
const verificationTone = {
  established: "bg-emerald-500/15 text-emerald-300", reported_checked: "bg-sky-500/15 text-sky-300",
  stated: "bg-zinc-500/15 text-zinc-300", ai_note_only: "bg-violet-500/15 text-violet-300",
  disputed: "bg-rose-500/15 text-rose-300", unsupported: "bg-rose-500/25 text-rose-200",
};
const Attrs = ({ x }) => (x?.verification || x?.said_by) ? (
  <span className="ml-1 inline-flex flex-wrap gap-1 align-middle" data-testid="item-attributes">
    {x.said_by && <span className="rounded bg-[#1e222e] px-1 font-mono text-[10px] text-muted-foreground">{x.said_by.replace(/_/g, " ")}</span>}
    {x.verification && <span className={`rounded px-1 font-mono text-[10px] ${verificationTone[x.verification] || ""}`}>{x.verification.replace(/_/g, " ")}</span>}
    {x.temporal === "historical" && <span className="rounded bg-amber-500/10 px-1 font-mono text-[10px] text-amber-200">historical</span>}
    {x.relevance === "background" && <span className="rounded bg-[#1e222e] px-1 font-mono text-[10px] text-muted-foreground">background</span>}
    {x.resolution === "unconfirmed" && <span className="rounded bg-rose-500/15 px-1 font-mono text-[10px] text-rose-300" title={x.resolution_note}>resolution unconfirmed</span>}
    {x.restored && <span className="rounded bg-sky-500/15 px-1 font-mono text-[10px] text-sky-300">restored</span>}
    {x.identifier_issues?.length > 0 && <span className="rounded bg-rose-500/25 px-1 font-mono text-[10px] text-rose-200">identifier differs from ticket</span>}
  </span>
) : null;

const checkLabels = {
  invalid_refs: "Invalid references", pseudo_refs: "References written in text", identifiers: "Identifiers not in the ticket",
  attribution: "Attribution corrected", verification: "Verification corrected", resolution: "Resolution not supported",
  consistency: "Open-issue consistency", issue_links: "Issue links", merged: "Duplicates merged",
  gendered_language: "Gendered language", chunks: "Changes between chunks", conversion: "Model output not placed as given",
};

export const Understanding = ({ u, onJump }) => {
  const statusTone = { resolved: "text-emerald-400", open: "text-amber-400", superseded: "text-zinc-400 line-through", unclear: "text-rose-300" };
  const checks = Object.entries(u.account_checks || {}).filter(([, v]) => v?.length);
  return (
    <section className="panel rise p-4" data-testid="ticket-understanding-panel">
      <div className="mb-3 flex items-center justify-between">
        <div><div className="eyebrow">Shared understanding</div><h2 className="text-base font-semibold">Ticket account</h2></div>
        <span className="text-[11px] text-muted-foreground">Summary and solution both start from this</span>
      </div>
      <div className="mb-3 rounded-md border border-amber-500/30 bg-amber-500/[0.06] p-3" data-testid="current-issue-panel">
        <div className="mb-1 flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-[0.14em] text-amber-400">
          <CircleDot className="h-3.5 w-3.5" />Current issue
          <span className={`ml-auto rounded border px-1.5 py-px font-mono text-[10px] normal-case tracking-normal ${u.current_issue?.has_open_issue ? "border-amber-500/30 text-amber-300" : "border-emerald-500/30 text-emerald-300"}`} data-testid="current-issue-open-flag">
            {u.current_issue?.has_open_issue ? "open" : "no open issue"}
          </span>
        </div>
        <p className="text-sm leading-relaxed">{u.current_issue?.text || "—"}<RefBadges refs={u.current_issue?.refs} onJump={onJump} /></p>
      </div>
      {(u.original_issue?.text || u.customer_objective?.text) && (
        <div className="mb-3 grid gap-3 md:grid-cols-2">
          <Block title="Original issue" icon={CircleDot} tone="text-zinc-300" testid="original-issue-panel">
            <p className="text-[13px]">{u.original_issue?.text || "—"}<Attrs x={u.original_issue} /><RefBadges refs={u.original_issue?.refs} onJump={onJump} /></p>
          </Block>
          <Block title="Customer objective" icon={Target} tone="text-cyan-300" testid="customer-objective-panel">
            <p className="text-[13px]">{u.customer_objective?.text || "—"}<Attrs x={u.customer_objective} /><RefBadges refs={u.customer_objective?.refs} onJump={onJump} /></p>
          </Block>
        </div>
      )}
      <div className="grid gap-3 md:grid-cols-2">
        {u.open_issues && (
          <Block title="Open issues" icon={CircleDot} tone="text-amber-400" testid="open-issues-list" count={u.open_issues.length}>
            <Items items={u.open_issues} render={(x) => <><span className="mr-1 font-mono text-[10px] text-muted-foreground">{x.id}</span>{x.text}<Attrs x={x} /><RefBadges refs={x.refs} onJump={onJump} /></>} />
          </Block>
        )}
        <Block title="Resolved" icon={CheckCircle2} tone="text-emerald-400" testid="resolved-issues-list" count={u.resolved_issues?.length}>
          <Items items={u.resolved_issues} render={(x) => <>{x.id && <span className="mr-1 font-mono text-[10px] text-muted-foreground">{x.id}</span>}{x.text}<Attrs x={x} /><RefBadges refs={x.refs} onJump={onJump} /></>} />
        </Block>
        <Block title="Unverified" icon={HelpCircle} tone="text-rose-400" testid="unverified-items-list" count={u.unverified?.length}>
          <Items items={u.unverified} render={(x) => <>{x.text}<Attrs x={x} /><RefBadges refs={x.refs} onJump={onJump} /></>} />
        </Block>
        <Block title="Already provided by customer" icon={KeyRound} tone="text-cyan-400" testid="provided-by-customer-list" count={u.provided_by_customer?.length}>
          <Items items={u.provided_by_customer} render={(x) => <><span className="break-all">{x.item}</span>
            {x.verification ? <Attrs x={x} /> : <span className={`ml-1 rounded px-1 font-mono text-[10px] ${x.verified ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300"}`}>{x.verified ? "verified" : "not verified"}</span>}
            <RefBadges refs={x.refs} onJump={onJump} /></>} />
        </Block>
        <Block title="Corrections applied" icon={GitMerge} tone="text-violet-400" testid="corrections-list" count={u.corrections?.length}>
          <Items items={u.corrections} render={(x) => <>{x.text}<RefBadges refs={[x.earlier_ref, x.later_ref].filter(Boolean)} onJump={onJump} /></>} />
        </Block>
        <Block title="Conflicts preserved" icon={AlertTriangle} tone="text-rose-300" testid="conflicts-list" count={u.conflicts?.length}>
          <Items items={u.conflicts} render={(x) => <>{x.text}<Attrs x={x} /><RefBadges refs={x.refs} onJump={onJump} /></>} />
        </Block>
        <Block title="Customer requests over time" icon={ListChecks} tone="text-blue-400" testid="customer-requests-list" count={u.customer_requests?.length}>
          <Items items={u.customer_requests} render={(x) => <><span className={`mr-1 font-mono text-[10px] uppercase ${statusTone[x.status]}`}>{x.status}</span>{x.text}<Attrs x={x} /><RefBadges refs={x.refs} onJump={onJump} /></>} />
        </Block>
        {u.missing_information && (
          <Block title="Missing information" icon={SearchX} tone="text-orange-300" testid="missing-information-list" count={u.missing_information.length}>
            <Items items={u.missing_information} render={(x) => <>{x.text}{x.why && <span className="text-muted-foreground"> · {x.why}</span>}<RefBadges refs={x.refs} onJump={onJump} /></>} />
          </Block>
        )}
        {u.participants && (
          <Block title="Participants (by role)" icon={Users} tone="text-zinc-300" testid="participants-list" count={u.participants.length}>
            <Items items={u.participants} render={(x) => <>{x.role} <span className="text-muted-foreground">· {x.entries} entr{x.entries === 1 ? "y" : "ies"}, {x.authors} author{x.authors === 1 ? "" : "s"}</span></>} />
          </Block>
        )}
      </div>
      <div className="mt-3 rounded-md border border-[#202534] bg-[#12151c] p-3" data-testid="key-facts-container">
        <div className="mb-2 text-[11px] font-bold uppercase tracking-[0.14em] text-muted-foreground">Key facts · {u.key_facts?.length || 0}</div>
        <Items items={u.key_facts} render={(x) => <><span className="mr-1.5 rounded bg-[#1e222e] px-1.5 py-px font-mono text-[10px] text-muted-foreground">{x.kind}</span><span className="break-words">{x.fact}</span><Attrs x={x} /><RefBadges refs={x.refs} onJump={onJump} /></>} />
      </div>
      {checks.length > 0 && (
        <div className="mt-3 rounded-md border border-rose-500/25 bg-rose-500/[0.04] p-3" data-testid="account-checks-panel">
          <div className="mb-2 flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-[0.14em] text-rose-300">
            <ShieldAlert className="h-3.5 w-3.5" />Checks by the agent's code
          </div>
          <ul className="space-y-1 text-[12px] text-foreground/85">
            {checks.map(([k, v]) => (
              <li key={k}><span className="font-semibold">{checkLabels[k] || k}</span> · {v.length}
                <span className="ml-1 text-muted-foreground">{v.slice(0, 3).map((x) => x.value || x.token || x.reason || x.text || x.field || "").filter(Boolean).join("; ")}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
};
