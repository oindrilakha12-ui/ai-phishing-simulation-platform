"use client";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/components/providers";
import { useToast } from "@/components/toast";
import { Badge, Button, Card, EmptyState, Input, Loading, PageHeader, STATUS_TONE, Table, Textarea, Select } from "@/components/ui";
import { api } from "@/lib/api";
import { dt, titleCase } from "@/lib/format";
import type { Page } from "@/lib/types";

type Report = { id: string; subject: string; status: string; heuristic_score: number | null; feedback: string | null; created_at: string };
type InboxSimulation = { campaign_id: string; name: string; subject: string; actions: string[] };

export default function ReportPhish() {
  const { user } = useAuth();
  const router = useRouter();
  const qc = useQueryClient();
  const toast = useToast();
  const [simulationId, setSimulationId] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (user && user.role !== "learner") router.replace("/");
  }, [user, router]);
  const inbox = useQuery({ queryKey: ["inbox"], queryFn: () => api<InboxSimulation[]>("/inbox") });
  const selectedSimulation = inbox.data?.find((item) => item.campaign_id === simulationId);
  const mine = useQuery({ queryKey: ["my-reports"], queryFn: () => api<Page<Report>>("/reports/mine", { query: { page_size: 20 } }) });

  if (user?.role !== "learner") return null;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedSimulation) return;
    setBusy(true);
    try {
      await api("/reports", { method: "POST", body: { campaign_id: selectedSimulation.campaign_id, subject: selectedSimulation.subject, raw_text: reason.trim() } });
      toast.push("success", "Thanks for reporting! A manager will review it and send feedback here.");
      setSimulationId("");
      setReason("");
      qc.invalidateQueries({ queryKey: ["notifications"] });
      setTimeout(() => qc.invalidateQueries({ queryKey: ["my-reports"] }), 500);
    } catch (err) {
      toast.error(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader title="Report a training simulation" subtitle="Choose the simulation from your inbox and tell us what seemed suspicious." />
      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="New report">
          <form onSubmit={submit} className="flex flex-col gap-3">
            <Select label="Training email subject" required value={simulationId} onChange={(e) => setSimulationId(e.target.value)}>
              <option value="">Choose an email from your simulation inbox</option>
              {inbox.data?.map((item) => <option key={item.campaign_id} value={item.campaign_id}>{item.subject} — {item.name}</option>)}
            </Select>
            {!inbox.isLoading && inbox.data?.length === 0 && <p className="text-sm text-slate-600">There are no training simulations in your inbox yet.</p>}
            <Textarea
              label="What seemed suspicious about this email?"
              hint="For example: an unexpected request, a strange sender, urgency, or a link that looked unusual."
              rows={8}
              required
              minLength={10}
              maxLength={2000}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
            <Button type="submit" loading={busy} disabled={!selectedSimulation || reason.trim().length < 10}>Submit report</Button>
          </form>
        </Card>
        <Card title="My reports">
          {mine.isLoading && <Loading />}
          {mine.data?.items.length === 0 && <EmptyState title="You haven't reported anything yet" />}
          {mine.data && mine.data.items.length > 0 && (
            <Table caption="My reports" head={["Subject", "Status", "Feedback", "When"]}>
              {mine.data.items.map((r) => (
                <tr key={r.id}>
                  <td className="px-2 py-1">{r.subject}</td>
                  <td className="px-2 py-1"><Badge tone={STATUS_TONE[r.status]}>{titleCase(r.status)}</Badge></td>
                  <td className="px-2 py-1 text-sm">{r.feedback ?? "—"}</td>
                  <td className="px-2 py-1">{dt(r.created_at)}</td>
                </tr>
              ))}
            </Table>
          )}
        </Card>
      </div>
    </>
  );
}
