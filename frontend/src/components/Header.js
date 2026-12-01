import { NavLink } from "react-router-dom";
import { Cpu, Database, History, Lock, Terminal } from "lucide-react";

const nav = [
  { to: "/", label: "Operator", icon: Terminal, testid: "nav-operator" },
  { to: "/kb", label: "Knowledge Base", icon: Database, testid: "nav-kb" },
  { to: "/runs", label: "Run history", icon: History, testid: "run-history-toggle-button" },
];

const Pill = ({ ok, label, testid }) => (
  <span data-testid={testid} className="hidden md:inline-flex items-center gap-1.5 rounded border border-[#282d3d] bg-[#12151c] px-2 py-1 font-mono text-[11px] text-muted-foreground">
    <span className={`h-1.5 w-1.5 rounded-full ${ok ? "bg-emerald-400 pulse-dot" : "bg-rose-500"}`} />
    {label}
  </span>
);

export const Header = ({ health, onLock }) => (
  <header className="sticky top-0 z-30 border-b border-[#282d3d] bg-[#12151c]/90 backdrop-blur-md">
    <div className="mx-auto flex h-14 max-w-[1720px] items-center gap-6 px-4 sm:px-6">
      <div className="flex items-center gap-2.5" data-testid="app-brand">
        <div className="flex h-8 w-8 items-center justify-center rounded-md border border-blue-500/40 bg-blue-500/10">
          <Cpu className="h-4 w-4 text-blue-400" />
        </div>
        <div className="leading-tight">
          <div className="font-display text-[15px] font-semibold">BridgeBot Ticket Agent</div>
          <div className="eyebrow !text-[9px]">analysis · summary · kb solution</div>
        </div>
      </div>
      <nav className="flex items-center gap-1">
        {nav.map(({ to, label, icon: Icon, testid }) => (
          <NavLink key={to} to={to} end data-testid={testid}
            className={({ isActive }) => `flex items-center gap-1.5 rounded-md px-3 py-1.5 text-sm transition-colors ${isActive ? "bg-[#1e222e] text-foreground" : "text-muted-foreground hover:text-foreground hover:bg-[#181b24]"}`}>
            <Icon className="h-3.5 w-3.5" />{label}
          </NavLink>
        ))}
      </nav>
      <div className="ml-auto flex items-center gap-2">
        <Pill testid="health-db" ok={health?.database?.connected} label={health?.database?.connected ? "postgres" : "db offline"} />
        <Pill testid="health-bm25" ok={health?.bm25_mode && health.bm25_mode !== "unavailable"} label={`bm25: ${health?.bm25_mode || "…"}`} />
        <Pill testid="health-vector" ok={health?.vector_search && health?.embedder?.status !== "failed"} label={`vector: ${health?.embedder?.status || "…"}`} />
        <Pill testid="health-warnings" ok={!health?.warnings?.length} label={`${health?.warnings?.length ?? 0} server warning${health?.warnings?.length === 1 ? "" : "s"}`} />
        <button type="button" onClick={onLock} title="Forget the access key in this tab" data-testid="lock-button"
          className="inline-flex items-center gap-1 rounded border border-[#282d3d] px-2 py-1 text-[11px] text-muted-foreground transition-colors hover:text-foreground">
          <Lock className="h-3 w-3" />Lock
        </button>
        <Pill testid="health-key" ok={health?.anthropic_key_configured} label={health?.anthropic_key_configured ? "anthropic key: env" : "anthropic key: per request"} />
      </div>
    </div>
  </header>
);
