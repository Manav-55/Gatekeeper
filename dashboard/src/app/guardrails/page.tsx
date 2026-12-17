import Link from "next/link";
import { api } from "@/lib/api";
import { when } from "@/lib/format";
import type { GuardrailEvent } from "@/lib/types";
import { Badge, ErrorBox } from "@/components/ui";

export const dynamic = "force-dynamic";

export default async function GuardrailsPage() {
  let events: GuardrailEvent[];
  try {
    events = await api<GuardrailEvent[]>("/admin/guardrail-events?limit=200");
  } catch (e) {
    return <ErrorBox error={e} />;
  }

  return (
    <>
      <h1>Guardrails</h1>
      <p className="sub">Every PII redaction and prompt-injection detection. Raw PII is never stored: only the kinds and counts are logged.</p>
      {events.length === 0 ? (
        <div className="empty">No guardrail events yet.</div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Time (UTC)</th><th>Tenant</th><th>Kind</th><th>Action</th><th>Detail</th><th>Request</th></tr></thead>
            <tbody>
              {events.map((e) => (
                <tr key={e.id}>
                  <td>{when(e.created_at)}</td>
                  <td>{e.tenant}</td>
                  <td>{e.kind}</td>
                  <td><Badge tone={e.action === "blocked" ? "bad" : "warn"}>{e.action}</Badge></td>
                  <td className="mono">{JSON.stringify(e.detail)}</td>
                  <td>{e.request_id ? <Link href={`/traces/${e.request_id}`} className="mono">{e.request_id.slice(0, 8)}</Link> : "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
