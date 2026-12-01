import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Accordion, AccordionContent, AccordionItem, AccordionTrigger } from "@/components/ui/accordion";

const Field = ({ label, children, hint }) => (
  <div className="space-y-1.5">
    <Label className="eyebrow">{label}</Label>
    {children}
    {hint && <p className="text-[11px] text-muted-foreground">{hint}</p>}
  </div>
);

const inputCls = "h-9 border-[#282d3d] bg-[#0c0e12] text-sm";

export const RequestSettings = ({ s, set, models }) => (
  <section className="panel rise p-4" style={{ animationDelay: "80ms" }} data-testid="request-settings-panel">
    <div className="eyebrow mb-3">Request settings</div>
    <div className="grid grid-cols-2 gap-3">
      <Field label="instance_id">
        <Input value={s.instance_id} onChange={(e) => set({ instance_id: e.target.value })} className={`${inputCls} font-mono`} data-testid="instance-id-input" />
      </Field>
      <Field label="Model">
        <Select value={s.model} onValueChange={(v) => set({ model: v })}>
          <SelectTrigger className={`${inputCls} font-mono`} data-testid="model-select-dropdown"><SelectValue /></SelectTrigger>
          <SelectContent>
            {models.map((m) => <SelectItem key={m} value={m} data-testid={`model-option-${m}`} className="font-mono text-xs">{m}</SelectItem>)}
          </SelectContent>
        </Select>
      </Field>
      <Field label="Linked source IDs" hint="Comma-separated KB entry IDs attached to the ticket by an agent">
        <Input value={s.linked} onChange={(e) => set({ linked: e.target.value })} className={`${inputCls} font-mono text-xs`} data-testid="linked-source-ids-input" />
      </Field>
      <Field label="Chunk size (chars)" hint="Threads longer than this are read in chronological chunks">
        <Input type="number" min={2000} value={s.chunk_chars} onChange={(e) => set({ chunk_chars: e.target.value })} className={`${inputCls} font-mono`} data-testid="chunk-chars-input" />
      </Field>
    </div>
    <div className="mt-3 flex items-center justify-between rounded-md border border-[#282d3d] bg-[#12151c] px-3 py-2.5">
      <div>
        <div className="text-sm font-medium">Test mode (don't save)</div>
        <p className="text-[11px] text-muted-foreground">Real KB query and Claude calls; nothing is written to the database or Zendesk</p>
      </div>
      <Switch checked={s.dry_run} onCheckedChange={(v) => set({ dry_run: v })} data-testid="dry-run-switch" />
    </div>
    <Accordion type="multiple" className="mt-2">
      <AccordionItem value="persona" className="border-[#202534]">
        <AccordionTrigger className="py-2.5 text-xs text-muted-foreground hover:no-underline" data-testid="persona-accordion-trigger">Persona and instructions</AccordionTrigger>
        <AccordionContent className="space-y-3">
          <Field label="Bot name"><Input value={s.bot_name} onChange={(e) => set({ bot_name: e.target.value })} className={inputCls} data-testid="bot-name-input" /></Field>
          <Field label="Persona"><Textarea value={s.persona} onChange={(e) => set({ persona: e.target.value })} className="min-h-[64px] border-[#282d3d] bg-[#0c0e12] text-sm" data-testid="persona-textarea" /></Field>
          <Field label="Custom instructions (suggested solution)"><Textarea value={s.custom_instructions} onChange={(e) => set({ custom_instructions: e.target.value })} className="min-h-[64px] border-[#282d3d] bg-[#0c0e12] text-sm" data-testid="custom-instructions-textarea" /></Field>
          <Field label="Summary instructions"><Textarea value={s.summary_instructions} onChange={(e) => set({ summary_instructions: e.target.value })} className="min-h-[64px] border-[#282d3d] bg-[#0c0e12] text-sm" data-testid="summary-instructions-textarea" /></Field>
        </AccordionContent>
      </AccordionItem>
      <AccordionItem value="key" className="border-[#202534]">
        <AccordionTrigger className="py-2.5 text-xs text-muted-foreground hover:no-underline" data-testid="api-key-accordion-trigger">Anthropic API key override</AccordionTrigger>
        <AccordionContent>
          <Field label="api_key" hint="Optional. Kept in this browser tab only and never stored in run logs. Leave empty to use ANTHROPIC_API_KEY on the server.">
            <Input type="password" autoComplete="off" value={s.api_key} onChange={(e) => set({ api_key: e.target.value })} className={`${inputCls} font-mono`} data-testid="api-key-input" />
          </Field>
        </AccordionContent>
      </AccordionItem>
    </Accordion>
  </section>
);
