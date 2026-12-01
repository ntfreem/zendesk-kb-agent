import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { Button } from "@/components/ui/button";
import { FileJson, MessageSquareText, ListOrdered, Upload } from "lucide-react";
import { ThreadPreview } from "@/components/ThreadPreview";

export const TicketInput = ({ tab, setTab, ticketJson, setTicketJson, query, setQuery, comments, jsonError, samples, onLoadSample }) => {
  const onFile = (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    f.text().then((t) => { setTicketJson(t); setTab("json"); });
    e.target.value = "";
  };
  return (
    <section className="panel rise p-4" data-testid="ticket-input-panel">
      <div className="mb-3 flex items-center justify-between gap-2">
        <div>
          <div className="eyebrow">Input</div>
          <h2 className="text-base font-semibold">Ticket data</h2>
        </div>
        <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-md border border-[#282d3d] px-2.5 py-1.5 text-xs text-muted-foreground transition-colors hover:text-foreground" data-testid="upload-ticket-json-label">
          <Upload className="h-3.5 w-3.5" /> Load JSON file
          <input type="file" accept=".json,application/json" className="hidden" onChange={onFile} data-testid="upload-ticket-json-input" />
        </label>
      </div>
      <div className="mb-3 flex flex-wrap gap-1.5" data-testid="sample-presets">
        {samples.map((s) => (
          <Button key={s.key} size="sm" variant="outline" onClick={() => onLoadSample(s)} data-testid={`load-sample-${s.key}`}
            className="h-7 border-[#282d3d] bg-[#12151c] text-[11.5px] hover:bg-[#1e222e]">{s.label}</Button>
        ))}
      </div>
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList className="bg-[#12151c]">
          <TabsTrigger value="json" data-testid="tab-json-input"><FileJson className="mr-1.5 h-3.5 w-3.5" />Ticket JSON</TabsTrigger>
          <TabsTrigger value="query" data-testid="tab-quick-query"><MessageSquareText className="mr-1.5 h-3.5 w-3.5" />Query</TabsTrigger>
          <TabsTrigger value="thread" data-testid="tab-thread-preview"><ListOrdered className="mr-1.5 h-3.5 w-3.5" />Thread ({comments.length})</TabsTrigger>
        </TabsList>
        <TabsContent value="json">
          <Textarea value={ticketJson} onChange={(e) => setTicketJson(e.target.value)} spellCheck={false} data-testid="ticket-input-textarea"
            placeholder='{"id": 123, "subject": "...", "status": "open", "requester_id": 9001, "comments": [{"id": 1, "author_id": 9001, "public": true, "created_at": "...", "body": "..."}]}'
            className="h-[420px] resize-none border-[#282d3d] bg-[#0c0e12] font-mono text-[12px] leading-relaxed scroll-thin" />
          {jsonError && <p className="mt-2 text-xs text-rose-400" data-testid="ticket-json-error">{jsonError}</p>}
        </TabsContent>
        <TabsContent value="query">
          <Textarea value={query} onChange={(e) => setQuery(e.target.value)} data-testid="quick-query-textarea"
            placeholder="Paste a customer message or a question to run against the KB. It is analyzed as a one-comment ticket."
            className="h-[420px] resize-none border-[#282d3d] bg-[#0c0e12] text-sm" />
        </TabsContent>
        <TabsContent value="thread">
          <div className="h-[420px] overflow-auto pr-1 scroll-thin"><ThreadPreview comments={comments} /></div>
        </TabsContent>
      </Tabs>
    </section>
  );
};
