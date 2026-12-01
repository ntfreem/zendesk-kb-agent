export const jumpToComment = (ref) => {
  const el = document.getElementById(`comment-${ref}`);
  if (!el) return false;
  el.scrollIntoView({ behavior: "smooth", block: "center" });
  el.classList.remove("flash");
  void el.offsetWidth;
  el.classList.add("flash");
  return true;
};

export const RefBadges = ({ refs = [], onJump }) => (
  <span className="ml-1 inline-flex flex-wrap gap-1 align-middle">
    {refs.map((r) => (
      <button key={r} type="button" data-testid={`ref-badge-${r}`} onClick={() => onJump?.(r)}
        className="rounded border border-amber-500/30 bg-amber-500/10 px-1.5 py-px font-mono text-[10.5px] text-amber-300 transition-colors hover:bg-amber-500/25">
        [{r}]
      </button>
    ))}
  </span>
);
