import Link from "next/link";
import { api } from "@/lib/api";
import { int, ms, shortId, statusTone, usd, when } from "@/lib/format";
import type { RequestRow, Tenant } from "@/lib/types";
import { Badge, ErrorBox } from "@/components/ui";

export const dynamic = "force-dynamic";

type Search = { tenant?: string; status?: string; cache?: string; model?: string };

export default async function TracesPage({ searchParams }: { searchParams: Promise<Search> }) {
  const sp = await searchParams;
  const qs = new URLSearchParams({ limit: "100" });
  if (sp.tenant) qs.set("tenant", sp.tenant);
  if (sp.status) qs.set("status", sp.status);
  if (sp.cache === "hit") qs.set("cache_hit", "true");
  if (sp.cache === "miss") qs.set("cache_hit", "false");
  if (sp.model) qs.set("model", sp.model);

  let rows: RequestRow[];
  let tenants: Tenant[];
  try {
    [rows, tenants] = await Promise.all([api<RequestRow[]>(`/admin/requests?${qs}`), api<Tenant[]>("/admin/tenants")]);
  } catch (e) {
    return <ErrorBox error={e} />;
  }

  return (
    <>
      <h1>Traces</h1>
      <p className="sub">The most recent 100 requests. Click a row for the span waterfall, upstream attempts and guardrail events.</p>

      <form className="filters" method="get">
        <select name="tenant" defaultValue={sp.tenant ?? ""} aria-label="Tenant">
          <option value="">All tenants</option>
          {tenants.map((t) => <option key={t.id} value={t.slug}>{t.slug}</option>)}
        </select>
        <select name="status" defaultValue={sp.status ?? ""} aria-label="Status">
          <option value="">Any status</option>
          {["ok", "error", "blocked", "rate_limited", "budget_exceeded"].map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <select name="cache" defaultValue={sp.cache ?? ""} aria-label="Cache">
          <option value="">Cache: any</option>
          <option value="hit">Cache hits</option>
          <option value="miss">Cache misses</option>
        </select>
        <input name="model" placeholder="model used" defaultValue={sp.model ?? ""} aria-label="Model used" />
        <button type="submit">Filter</button>
      </form>

      {rows.length === 0 ? (
        <div className="empty">No requests match.</div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Time (UTC)</th><th>Tenant</th><th>Status</th><th>Model</th><th>Task</th><th>Cache</th>
                <th className="num">Tokens</th><th className="num">Cost</th><th className="num">Latency</th><th className="num">Overhead</th><th>Flags</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id}>
                  <td><Link href={`/traces/${r.id}`}>{when(r.created_at).slice(5, 19)}</Link> <span className="mono sub">{shortId(r.id)}</span></td>
                  <td>{r.tenant}</td>
                  <td><Badge tone={statusTone(r.status)}>{r.status}{r.http_status && r.status !== "ok" ? ` ${r.http_status}` : ""}</Badge></td>
                  <td className="mono">
                    {r.model_used ?? "–"} {r.fallback_from ? <Badge tone="warn">failover from {r.fallback_from}</Badge> : null}
                  </td>
                  <td>{r.task_type ?? "–"}</td>
                  <td>{r.cache_hit ? <Badge tone="ok">hit {r.cache_similarity ? r.cache_similarity.toFixed(2) : ""}</Badge> : <span className="sub">miss</span>}</td>
                  <td className="num">{int(r.prompt_tokens + r.completion_tokens)}</td>
                  <td className="num">{usd(r.cost_usd)}</td>
                  <td className="num">{ms(r.latency_ms)}</td>
                  <td className="num">{ms(r.gateway_overhead_ms)}</td>
                  <td>{(r.guardrail_flags ?? []).map((f) => <Badge key={f} tone="warn">{f}</Badge>)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
