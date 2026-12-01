const roleTone = (role) => role === "Customer"
  ? "text-amber-300 border-amber-500/30 bg-amber-500/10"
  : role?.includes("internal") ? "text-violet-300 border-violet-500/30 bg-violet-500/10"
  : "text-cyan-300 border-cyan-500/30 bg-cyan-500/10";

export const clientComments = (ticket) => {
  if (!ticket || typeof ticket !== "object") return [];
  let raw = (Array.isArray(ticket.comments) ? ticket.comments : []).filter((c) => c && typeof c === "object");
  if (!raw.length && ticket.description) raw = [{ id: "desc", author_id: ticket.requester_id, public: true, body: ticket.description }];
  return raw.map((c, i) => ({ c, i }))
    .sort((a, b) => String(a.c.created_at || "").localeCompare(String(b.c.created_at || "")) || a.i - b.i)
    .map(({ c, i }, n) => {
      const isCustomer = ticket.requester_id != null && c.author_id === ticket.requester_id;
      const role = isCustomer ? "Customer" : c.public === false ? "Agent (internal note)" : "Agent";
      return { ref: `c${c.id ?? i + 1}`, n: n + 1, role, created_at: c.created_at, author_id: c.author_id, body: c.body || "" };
    });
};

export const ThreadPreview = ({ comments }) => {
  if (!comments.length) return <p className="p-6 text-sm text-muted-foreground" data-testid="thread-empty">No comments to preview. Paste a ticket JSON first.</p>;
  return (
    <ol className="space-y-2" data-testid="thread-preview-list">
      {comments.map((c) => (
        <li key={c.ref} id={`comment-${c.ref}`} data-testid={`thread-comment-${c.ref}`} className="rounded-md border border-[#202534] bg-[#12151c] p-3">
          <div className="mb-1.5 flex flex-wrap items-center gap-2">
            <span className="font-mono text-[11px] text-amber-300">[{c.ref}]</span>
            <span className="font-mono text-[11px] text-muted-foreground">#{c.n}</span>
            <span className={`rounded border px-1.5 py-px text-[10.5px] font-medium ${roleTone(c.role)}`}>{c.role}</span>
            <span className="ml-auto font-mono text-[10.5px] text-muted-foreground">{c.created_at || "no timestamp"}</span>
          </div>
          <p className="whitespace-pre-wrap break-words text-[13px] leading-relaxed text-foreground/90 max-h-56 overflow-auto scroll-thin">{c.body}</p>
        </li>
      ))}
    </ol>
  );
};
