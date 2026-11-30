"use client";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useAuth } from "@/components/providers";
import { api } from "@/lib/api";
import type { Campaign, Department, Page, Template } from "@/lib/types";
import { Badge, Button, EmptyState, Input, Loading, Select, STATUS_TONE, Textarea } from "./ui";

export type CampaignFormValue = {
  name: string;
  description: string;
  template_id: string;
  department_ids: string[];
  target_ids: string[];
  scheduled_at: string;
};

export function toFormValue(c?: Campaign): CampaignFormValue {
  return {
    name: c?.name ?? "",
    description: c?.description ?? "",
    template_id: c?.template_id ?? "",
    department_ids: c?.department_ids ?? [],
    target_ids: c?.target_ids ?? [],
    scheduled_at: c?.scheduled_at ? c.scheduled_at.slice(0, 16) : "",
  };
}

export function CampaignForm({ initial, onSubmit, submitLabel }: { initial: CampaignFormValue; onSubmit: (v: CampaignFormValue) => Promise<void>; submitLabel: string }) {
  const { user } = useAuth();
  const canSelectEmployees = user?.role === "manager" || user?.role === "org_admin";
  const [v, setV] = useState(initial);
  const [busy, setBusy] = useState(false);
  const templates = useQuery({ queryKey: ["templates", "all"], queryFn: () => api<Page<Template>>("/templates", { query: { page_size: 100, sort: "name", order: "asc" } }) });
  const depts = useQuery({ queryKey: ["departments"], queryFn: () => api<Page<Department>>("/departments", { query: { page_size: 100 } }), enabled: !canSelectEmployees });
  const employees = useQuery({ queryKey: ["targets", "campaign-assignees"], queryFn: () => api<Page<{ id: string; full_name: string; email: string }>>("/targets", { query: { page_size: 200, employee_only: true } }), enabled: canSelectEmployees });
  if (templates.isLoading || (canSelectEmployees ? employees.isLoading : depts.isLoading)) return <Loading />;
  const approvedTemplates = templates.data?.items.filter((t) => t.approval_status === "approved") ?? [];
  const selected = approvedTemplates.find((t) => t.id === v.template_id);
  const toggleDept = (id: string) =>
    setV((s) => ({ ...s, department_ids: s.department_ids.includes(id) ? s.department_ids.filter((x) => x !== id) : [...s.department_ids, id] }));
  const toggleEmployee = (id: string) =>
    setV((s) => ({ ...s, target_ids: s.target_ids.includes(id) ? s.target_ids.filter((x) => x !== id) : [...s.target_ids, id] }));

  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        try {
          await onSubmit(v);
        } finally {
          setBusy(false);
        }
      }}
    >
      <Input label="Name" required minLength={3} maxLength={120} value={v.name} onChange={(e) => setV({ ...v, name: e.target.value })} />
      <Textarea label="Description" rows={2} value={v.description} onChange={(e) => setV({ ...v, description: e.target.value })} />
      <Select label="Template (fictional brand, watermarked)" value={v.template_id} onChange={(e) => setV({ ...v, template_id: e.target.value })}>
        <option value="">— choose a template —</option>
        {(["easy", "medium", "hard"] as const).map((tier) => (
          <optgroup key={tier} label={`Difficulty: ${tier}`}>
            {approvedTemplates.filter((t) => t.difficulty === tier).map((t) => (
              <option key={t.id} value={t.id}>{t.name} ({t.brand})</option>
            ))}
          </optgroup>
        ))}
      </Select>
      {!approvedTemplates.length && <p className="text-sm text-amber-700">No approved templates yet. Create or approve one in Templates before building this campaign.</p>}
      {selected && (
        <p className="text-sm">
          <Badge tone={STATUS_TONE[selected.difficulty]}>{selected.difficulty}</Badge> Subject: “{selected.subject}” · {selected.red_flags.length} red flags
        </p>
      )}
      {canSelectEmployees ? <fieldset>
        <legend className="mb-1 text-sm font-medium">Employees {user?.role === "manager" ? "in your department" : "to include"}</legend>
        {!employees.data?.items.length ? <EmptyState title="No employee accounts available" hint="Invite employees before assigning them to this campaign." /> : (
          <div className="flex max-h-56 flex-col gap-2 overflow-y-auto rounded border border-slate-200 p-2 dark:border-slate-700">
            {employees.data.items.map((employee) => <label key={employee.id} className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={v.target_ids.includes(employee.id)} onChange={() => toggleEmployee(employee.id)} />
              <span>{employee.full_name} <span className="text-slate-500">({employee.email})</span></span>
            </label>)}
          </div>
        )}
      </fieldset> : <fieldset>
        <legend className="mb-1 text-sm font-medium">Target departments (synthetic people)</legend>
        <div className="flex flex-wrap gap-2">
          {depts.data?.items.map((d) => (
            <label key={d.id} className="flex items-center gap-2 rounded border border-slate-300 px-2 py-1 text-sm dark:border-slate-600">
              <input type="checkbox" checked={v.department_ids.includes(d.id)} onChange={() => toggleDept(d.id)} />
              {d.name}
            </label>
          ))}
        </div>
      </fieldset>}
      <Input
        label="Scheduled start (optional)"
        type="datetime-local"
        hint="Scheduling is synthetic: at this time the campaign becomes active and in-app previews appear."
        value={v.scheduled_at}
        onChange={(e) => setV({ ...v, scheduled_at: e.target.value })}
      />
      <div>
        <Button type="submit" loading={busy} disabled={canSelectEmployees && v.target_ids.length === 0}>{submitLabel}</Button>
      </div>
    </form>
  );
}

export function formToPayload(v: CampaignFormValue) {
  return {
    name: v.name,
    description: v.description,
    template_id: v.template_id || null,
    department_ids: v.target_ids.length ? [] : v.department_ids,
    target_ids: v.target_ids,
    scheduled_at: v.scheduled_at ? new Date(v.scheduled_at).toISOString() : null,
  };
}
