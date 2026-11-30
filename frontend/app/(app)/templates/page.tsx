"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useToast } from "@/components/toast";
import { Badge, Button, Card, EmptyState, ErrorState, Input, Loading, PageHeader, Pagination, Select, STATUS_TONE, Table, Textarea, TLink } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import { d } from "@/lib/format";
import type { Page, RedFlag, Template } from "@/lib/types";

type Meta = { fictional_brands: string[]; red_flag_categories: string[]; watermark: string };
type Theme = { title: string; topic: string; reason: string };
type ThemeResponse = { available: boolean; demo_mode: boolean; reason?: string; themes: Theme[] };
type GeneratedEmail = { subject: string; body_text: string; fictional_brand: string; difficulty: "easy" | "medium" | "hard"; red_flags: RedFlag[]; campaign_name?: string; campaign_description?: string; watermark?: string };
type Employee = { id: string; full_name: string; email: string; department_name?: string | null };

function CreateTemplate({ onDone }: { onDone: () => void }) {
  const toast = useToast();
  const meta = useQuery({ queryKey: ["template-meta"], queryFn: () => api<Meta>("/templates/meta") });
  const [f, setF] = useState({
    name: "", brand: "Globex", category: "credentials", difficulty: "easy", subject: "", sender_name: "",
    sender_email: "notice@globex-alerts.example", body_html: "<p>Dear employee,</p><p>…</p>",
  });
  const [flags, setFlags] = useState<RedFlag[]>([{ id: "f1", category: "greeting", description: "", cue: "" }]);
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      await api("/templates", { method: "POST", body: { ...f, red_flags: flags } });
      toast.push("success", "Template created (watermark enforced)");
      onDone();
    } catch (err) {
      toast.error(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title="New training template" className="mb-4">
      <p className="mb-3 text-sm text-slate-600 dark:text-slate-400">
        Rules: fictional brands only, sender and links on reserved <code>.example</code> domains, at least one red flag, no forms/scripts.
        The “{meta.data?.watermark}” banner is added automatically.
      </p>
      <form onSubmit={submit} className="grid gap-3 md:grid-cols-2">
        <Input label="Name" required value={f.name} onChange={set("name")} />
        <Select label="Fictional brand" value={f.brand} onChange={set("brand")}>
          {meta.data?.fictional_brands.map((b) => <option key={b}>{b}</option>)}
        </Select>
        <Input label="Category" value={f.category} onChange={set("category")} />
        <Select label="Difficulty" value={f.difficulty} onChange={set("difficulty")}>
          <option>easy</option><option>medium</option><option>hard</option>
        </Select>
        <Input label="Subject" required value={f.subject} onChange={set("subject")} />
        <Input label="Sender name" required value={f.sender_name} onChange={set("sender_name")} />
        <Input label="Sender email (.example only)" required value={f.sender_email} onChange={set("sender_email")} />
        <div className="md:col-span-2">
          <Textarea label="Body HTML (sanitised on preview)" rows={5} value={f.body_html} onChange={set("body_html")} />
        </div>
        <fieldset className="md:col-span-2">
          <legend className="mb-2 text-sm font-medium">Red flags</legend>
          {flags.map((fl, i) => (
            <div key={i} className="mb-2 grid gap-2 md:grid-cols-[140px_1fr_1fr_auto]">
              <Select label={`Flag ${i + 1} category`} value={fl.category} onChange={(e) => setFlags(flags.map((x, j) => (j === i ? { ...x, category: e.target.value } : x)))}>
                {meta.data?.red_flag_categories.map((c) => <option key={c}>{c}</option>)}
              </Select>
              <Input label="Why it's suspicious" required value={fl.description} onChange={(e) => setFlags(flags.map((x, j) => (j === i ? { ...x, description: e.target.value } : x)))} />
              <Input label="Cue (exact text to highlight)" value={fl.cue} onChange={(e) => setFlags(flags.map((x, j) => (j === i ? { ...x, cue: e.target.value } : x)))} />
              <Button type="button" variant="ghost" className="self-end" aria-label={`Remove flag ${i + 1}`} disabled={flags.length === 1} onClick={() => setFlags(flags.filter((_, j) => j !== i))}>✕</Button>
            </div>
          ))}
          <Button type="button" variant="secondary" onClick={() => setFlags([...flags, { id: `f${flags.length + 1}`, category: "link", description: "", cue: "" }])}>
            Add red flag
          </Button>
        </fieldset>
        <div className="md:col-span-2"><Button type="submit" loading={busy}>Create template</Button></div>
      </form>
    </Card>
  );
}

export default function TemplatesPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [page, setPage] = useState(1);
  const [difficulty, setDifficulty] = useState("");
  const [q, setQ] = useState("");
  const [creating, setCreating] = useState(false);
  const [themes, setThemes] = useState<Theme[]>([]);
  const [aiUnavailable, setAiUnavailable] = useState(false);
  const [aiReason, setAiReason] = useState("");
  const [themeLoading, setThemeLoading] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [generatingTheme, setGeneratingTheme] = useState<string | null>(null);
  const [generated, setGenerated] = useState<GeneratedEmail | null>(null);
  const [selectedTargetIds, setSelectedTargetIds] = useState<string[]>([]);
  const employees = useQuery({ queryKey: ["targets", "ai-campaign-assignees"], queryFn: () => api<Page<Employee>>("/targets", { query: { page_size: 200, employee_only: true } }) });
  const list = useQuery({
    queryKey: ["templates", page, difficulty, q],
    queryFn: () => api<Page<Template>>("/templates", { query: { page, page_size: 10, difficulty, q } }),
    placeholderData: (p) => p,
  });
  async function review(template: Template, status: "approved" | "rejected") {
    try {
      const result = await api<{ campaign_id: string | null }>(`/templates/${template.id}/review`, { method: "POST", body: { status } });
      toast.push("success", result.campaign_id ? "Email approved; AI campaign draft created with selected employees" : `Template ${status}`);
      qc.invalidateQueries({ queryKey: ["templates"] });
      if (result.campaign_id) qc.invalidateQueries({ queryKey: ["campaigns"] });
    } catch (err) { toast.error(err); }
  }
  async function loadThemes() {
    setThemeLoading(true);
    setAiUnavailable(false);
    setAiReason("");
    setThemes([]);
    setGenerated(null);
    try {
      const response = await api<ThemeResponse>("/templates/ai-themes");
      setThemes(response.themes);
      setAiUnavailable(!response.available);
      setAiReason(response.reason ?? "");
    } catch (err) {
      setAiUnavailable(true);
      setAiReason(err instanceof ApiError ? err.message : "backend_unreachable");
    } finally { setThemeLoading(false); }
  }
  async function generateEmail(theme: Theme) {
    setGenerating(true);
    setGeneratingTheme(theme.title);
    setGenerated(null);
    try {
      const response = await api<{ result: GeneratedEmail & { validator?: { replaced_with_safe_default?: boolean } }; demo_mode: boolean }>("/ai/generate", {
        method: "POST", body: { topic: theme.topic, difficulty: "medium" },
      });
      if (response.demo_mode || response.result?.validator?.replaced_with_safe_default || !response.result?.subject || !response.result?.body_text) {
        setAiUnavailable(true);
        setAiReason("generation_unavailable");
        return;
      }
      setGenerated(response.result);
    } catch (err) {
      setAiUnavailable(true);
      setAiReason(err instanceof ApiError ? err.message : "generation_unavailable");
    } finally { setGenerating(false); setGeneratingTheme(null); }
  }
  async function submitGenerated() {
    if (!generated) return;
    try {
      const saved = await api<{ name: string }>("/ai/generate/save", {
        method: "POST", body: { subject: generated.subject, body_text: generated.body_text,
          fictional_brand: generated.fictional_brand, difficulty: generated.difficulty, red_flags: generated.red_flags,
          campaign_name: generated.campaign_name, campaign_description: generated.campaign_description,
          target_ids: selectedTargetIds },
      });
      toast.push("success", `Submitted “${saved.name}” for manager/admin approval`);
      setGenerated(null);
      qc.invalidateQueries({ queryKey: ["templates"] });
    } catch (err) { toast.error(err); }
  }
  return (
    <>
      <PageHeader
        title="Templates & preview sandbox"
        subtitle="Fictional-brand, watermarked training lures with annotated red flags."
        actions={<Button onClick={() => setCreating((c) => !c)}>{creating ? "Close" : "New template"}</Button>}
      />
      <Card title="Create a template with AI" className="mb-4">
        <p className="mb-3 text-sm text-slate-600 dark:text-slate-400">Ask AI for seven timely, trend-inspired training themes, choose one, and generate both a fictional, watermarked email and its campaign draft. Select employees below. A manager or admin must approve the email; approval creates the assigned campaign as a draft.</p>
        <fieldset className="mb-4">
          <legend className="mb-1 text-sm font-medium">Employees to assign to the campaign</legend>
          {employees.isLoading ? <Loading /> : !employees.data?.items.length ? <p className="text-sm text-amber-700">No active employee accounts are available to assign.</p> : (
            <div className="flex max-h-48 flex-col gap-2 overflow-y-auto rounded border border-slate-200 p-2 dark:border-slate-700">
              {employees.data.items.map((employee) => <label key={employee.id} className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={selectedTargetIds.includes(employee.id)} onChange={() => setSelectedTargetIds((ids) => ids.includes(employee.id) ? ids.filter((id) => id !== employee.id) : [...ids, employee.id])} />
                <span>{employee.full_name} <span className="text-slate-500">({employee.email}{employee.department_name ? ` · ${employee.department_name}` : ""})</span></span>
              </label>)}
            </div>
          )}
        </fieldset>
        <Button type="button" onClick={loadThemes} loading={themeLoading}>Recommend 7 themes</Button>
        {aiUnavailable && <p role="status" className="mt-3 rounded border border-amber-400 bg-amber-50 p-3 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-200">{aiReason === "network_unreachable" ? "The backend cannot reach its AI provider. Check backend internet, firewall, or proxy access." : aiReason === "provider_timeout" ? "The AI provider timed out. Try again in a moment." : aiReason === "provider_auth_error" ? "The AI provider rejected its API key. Check the backend AI credentials." : aiReason === "provider_rate_limited" ? "The AI provider rate limit or quota was reached." : aiReason === "no_live_provider" ? "No live AI provider is configured. Configure an AI provider and API key in the backend." : aiReason === "generation_unavailable" || aiReason === "invalid_provider_response" ? "The AI provider returned a demo or unusable response instead of a live training email." : aiReason || "The AI provider could not generate a usable response."} Use “New template” below to create the training email manually.</p>}
        {themes.length > 0 && <ol className="mt-4 grid gap-3 md:grid-cols-2">
          {themes.map((theme, index) => <li key={`${theme.title}-${index}`} className="rounded border border-slate-200 p-3 dark:border-slate-700">
            <h3 className="font-semibold">{index + 1}. {theme.title}</h3>
            <p className="my-2 text-sm text-slate-600 dark:text-slate-400">{theme.reason}</p>
            <Button type="button" variant="secondary" loading={generatingTheme === theme.title} disabled={generating} aria-label={`Generate email and campaign for ${theme.title}`} onClick={() => generateEmail(theme)}>Generate email and campaign</Button>
          </li>)}
        </ol>}
        {generating && <p role="status" className="mt-4 text-sm">Generating a fictional training email…</p>}
        {generated && <div className="mt-4 rounded border border-blue-300 p-4 dark:border-blue-800">
          <div className="mb-3 rounded bg-red-700 px-3 py-1 text-center text-xs font-bold text-white">SIMULATION — TRAINING ONLY</div>
          <p className="text-sm"><b>Campaign:</b> {generated.campaign_name ?? "AI awareness campaign"}</p>
          {generated.campaign_description && <p className="mt-1 text-sm">{generated.campaign_description}</p>}
          <p className="my-2 text-xs text-slate-600 dark:text-slate-400">Assigned employees: {selectedTargetIds.length}</p>
          <p className="text-sm"><b>Fictional brand:</b> {generated.fictional_brand} · <b>Subject:</b> {generated.subject}</p>
          <p className="my-3 whitespace-pre-wrap text-sm">{generated.body_text}</p>
          <p className="mb-3 text-xs text-slate-600 dark:text-slate-400">{generated.red_flags.length} red flags will be included for review.</p>
          {selectedTargetIds.length === 0 && <p className="mb-3 text-sm text-amber-700 dark:text-amber-300">Select at least one employee above before submitting for approval.</p>}
          <Button type="button" disabled={selectedTargetIds.length === 0} onClick={submitGenerated}>Submit email and campaign for approval</Button>
        </div>}
      </Card>
      {creating && <CreateTemplate onDone={() => { setCreating(false); qc.invalidateQueries({ queryKey: ["templates"] }); }} />}
      <div className="mb-3 grid gap-3 sm:grid-cols-2">
        <Input label="Search" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} />
        <Select label="Difficulty" value={difficulty} onChange={(e) => { setDifficulty(e.target.value); setPage(1); }}>
          <option value="">All</option><option>easy</option><option>medium</option><option>hard</option>
        </Select>
      </div>
      {list.isLoading && <Loading />}
      {list.error && <ErrorState error={list.error} onRetry={() => list.refetch()} />}
      {list.data?.items.length === 0 && <EmptyState title="No templates found" />}
      {list.data && list.data.items.length > 0 && (
        <>
          <Table caption="Templates" head={["Name", "Brand", "Difficulty", "Review", "Red flags", "Version", "Source", "Updated", "Actions"]}>
            {list.data.items.map((t) => (
              <tr key={t.id}>
                <td className="px-2 py-2"><TLink href={`/templates/${t.id}`}>{t.name}</TLink></td>
                <td className="px-2 py-2">{t.brand}</td>
                <td className="px-2 py-2"><Badge tone={STATUS_TONE[t.difficulty] ?? "amber"}>{t.difficulty}</Badge></td>
                <td className="px-2 py-2"><Badge tone={t.approval_status === "approved" ? "green" : t.approval_status === "pending" ? "amber" : "red"}>{t.approval_status}</Badge>{t.review_note && <p className="max-w-40 text-xs">{t.review_note}</p>}</td>
                <td className="px-2 py-2">{t.red_flags.length}</td>
                <td className="px-2 py-2">v{t.version}</td>
                <td className="px-2 py-2">{t.source === "ai_demo" ? <Badge tone="amber">AI (demo)</Badge> : t.source}</td>
                <td className="px-2 py-2">{d(t.updated_at)}</td>
                <td className="px-2 py-2">{t.source.startsWith("ai") && t.approval_status === "pending" ? <div className="flex gap-1"><Button type="button" onClick={() => review(t, "approved")}>Approve</Button><Button type="button" variant="secondary" onClick={() => review(t, "rejected")}>Reject</Button></div> : t.generated_campaign_id ? <TLink href={`/campaigns/${t.generated_campaign_id}`}>View AI campaign</TLink> : t.source.startsWith("ai") && t.approval_status === "approved" ? <TLink href={`/campaigns/new?template=${t.id}`}>Build campaign</TLink> : "—"}</td>
              </tr>
            ))}
          </Table>
          <Pagination page={page} pageSize={10} total={list.data.total} onPage={setPage} />
        </>
      )}
    </>
  );
}
