import { useState } from "react";
import { KeyRound, Loader2 } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { accessKey, checkAccessKey, errorText } from "@/lib/api";

export const AccessGate = ({ onUnlock, rejected }) => {
  const [key, setKey] = useState("");
  const [error, setError] = useState(rejected ? "The access key was rejected. Enter it again." : "");
  const [busy, setBusy] = useState(false);
  const submit = async (e) => {
    e.preventDefault();
    if (!key.trim()) return;
    setBusy(true); setError("");
    try {
      const health = await checkAccessKey(key.trim());
      accessKey.set(key.trim());
      onUnlock(health);
    } catch (err) {
      setError(err?.response?.status === 401 ? "Invalid access key." : errorText(err));
    } finally { setBusy(false); }
  };
  return (
    <div className="relative z-10 flex min-h-screen items-center justify-center px-4" data-testid="access-gate">
      <form onSubmit={submit} className="panel rise w-full max-w-md space-y-4 p-6">
        <div className="flex items-center gap-2.5">
          <div className="flex h-9 w-9 items-center justify-center rounded-md border border-blue-500/40 bg-blue-500/10"><KeyRound className="h-4 w-4 text-blue-400" /></div>
          <div><div className="eyebrow">BridgeBot Ticket Agent</div><h1 className="text-xl font-semibold">Access key required</h1></div>
        </div>
        <p className="text-sm text-muted-foreground">Enter the agent's access key (TICKET_AGENT_ACCESS_KEY). It is kept in this browser tab only and sent as the X-Access-Key header.</p>
        <Input type="password" autoComplete="off" autoFocus value={key} onChange={(e) => setKey(e.target.value)} placeholder="Access key"
          className="h-10 border-[#282d3d] bg-[#0c0e12] font-mono" data-testid="access-key-input" />
        {error && <p className="text-sm text-rose-400" data-testid="access-key-error">{error}</p>}
        <Button type="submit" disabled={busy} className="h-10 w-full bg-blue-600 hover:bg-blue-700" data-testid="access-key-submit-button">
          {busy && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}Unlock
        </Button>
      </form>
    </div>
  );
};
