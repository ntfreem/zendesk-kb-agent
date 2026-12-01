import { CheckCircle2, CircleDot, HelpCircle, KeyRound, GitMerge, AlertTriangle, ListChecks } from "lucide-react";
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

export const Understanding = ({ u, onJump }) => {
  const statusTone = { resolved: "text-emerald-400", open: "text-amber-400", superseded: "text-zinc-400 line-through" };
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
      <div className="grid gap-3 md:grid-cols-2">
        <Block title="Resolved" icon={CheckCircle2} tone="text-emerald-400" testid="resolved-issues-list" count={u.resolved_issues?.length}>
          <Items items={u.resolved_issues} render={(x) => <>{x.text}<RefBadges refs={x.refs} onJump={onJump} /></>} />
        </Block>
        <Block title="Unverified" icon={HelpCircle} tone="text-rose-400" testid="unverified-items-list" count={u.unverified?.length}>
          <Items items={u.unverified} render={(x) => <>{x.text}<RefBadges refs={x.refs} onJump={onJump} /></>} />
        </Block>
        <Block title="Already provided by customer" icon={KeyRound} tone="text-cyan-400" testid="provided-by-customer-list" count={u.provided_by_customer?.length}>
          <Items items={u.provided_by_customer} render={(x) => <><span className="break-all">{x.item}</span>
            <span className={`ml-1 rounded px-1 font-mono text-[10px] ${x.verified ? "bg-emerald-500/15 text-emerald-300" : "bg-rose-500/15 text-rose-300"}`}>{x.verified ? "verified" : "not verified"}</span>
            <RefBadges refs={x.refs} onJump={onJump} /></>} />
        </Block>
        <Block title="Corrections applied" icon={GitMerge} tone="text-violet-400" testid="corrections-list" count={u.corrections?.length}>
          <Items items={u.corrections} render={(x) => <>{x.text}<RefBadges refs={[x.earlier_ref, x.later_ref].filter(Boolean)} onJump={onJump} /></>} />
        </Block>
        <Block title="Conflicts preserved" icon={AlertTriangle} tone="text-rose-300" testid="conflicts-list" count={u.conflicts?.length}>
          <Items items={u.conflicts} render={(x) => <>{x.text}<RefBadges refs={x.refs} onJump={onJump} /></>} />
        </Block>
        <Block title="Customer requests over time" icon={ListChecks} tone="text-blue-400" testid="customer-requests-list" count={u.customer_requests?.length}>
          <Items items={u.customer_requests} render={(x) => <><span className={`mr-1 font-mono text-[10px] uppercase ${statusTone[x.status]}`}>{x.status}</span>{x.text}<RefBadges refs={x.refs} onJump={onJump} /></>} />
        </Block>
      </div>
      <div className="mt-3 rounded-md border border-[#202534] bg-[#12151c] p-3" data-testid="key-facts-container">
        <div className="mb-2 text-[11px] font-bold uppercase tracking-[0.14em] text-muted-foreground">Key facts · {u.key_facts?.length || 0}</div>
        <Items items={u.key_facts} render={(x) => <><span className="mr-1.5 rounded bg-[#1e222e] px-1.5 py-px font-mono text-[10px] text-muted-foreground">{x.kind}</span><span className="break-words">{x.fact}</span><RefBadges refs={x.refs} onJump={onJump} /></>} />
      </div>
    </section>
  );
};
