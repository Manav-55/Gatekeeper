import Link from "next/link";
import { api } from "@/lib/api";
import { int, pct, usd, when } from "@/lib/format";
import type { TenantDetail } from "@/lib/types";
import { Badge, BudgetBar, ErrorBox, Kpi } from "@/components/ui";

export const dynamic = "force-dynamic";

export default async function TenantPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  let d: TenantDetail;
  try {
    d = await api<TenantDetail>(`/admin/tenants/${encodeURIComponent(id)}`);
  } catch (e) {
    return <ErrorBox error={e} />;
  }
  const t = d.tenant;
  const totalReq = d.daily.reduce((a, r) => a + r.requests, 0);
  const totalHits = d.daily.reduce((a, r) => a + r.cache_hits, 0);
  const totalSaved = d.daily.reduce((a, r) => a + r.saved_usd, 0);

  return (
    <>
      <div className="row">
        <div>
          <h1>{t.slug} <Badge tone={t.status === "active" ? "ok" : "warn"}>{t.status}</Badge></h1>
          <p className="sub">{t.name}</p>
        </div>
        <Link className="pill" href={`/traces?tenant=${t.slug}`}>View traces →</Link>
      </div>

      <div className="grid">
        <Kpi label="Spend this month" value={usd(d.spent_month_usd)} note={t.monthly_budget_usd === null ? "no budget cap" : `of ${usd(t.monthly_budget_usd)}`} />
        <Kpi label="Requests (14 days)" value={int(totalReq)} />
        <Kpi label="Cache hit rate (14 days)" value={pct((totalHits / Math.max(1, totalReq)) * 100)} />
        <Kpi label="Saved by cache (14 days)" value={usd(totalSaved)} tone={totalSaved > 0 ? "good" : undefined} />
      </div>
      <div className="card" style={{ marginTop: 12 }}>
        <div className="sub" style={{ margin: 0 }}>Budget</div>
        <BudgetBar spent={d.spent_month_usd} budget={t.monthly_budget_usd} />
      </div>

      <h2>Configuration</h2>
      <div className="card">
        <dl className="kv">
          <dt>Rate limit</dt><dd>{int(t.rpm_limit)} requests / minute</dd>
          <dt>Routing policy</dt><dd>{t.routing_policy}</dd>
          <dt>Allowed models</dt><dd>{t.allowed_models ? t.allowed_models.join(", ") : "all models"}</dd>
          <dt>Semantic cache</dt><dd>{t.cache_enabled ? "enabled" : "disabled"}</dd>
          <dt>PII guardrail</dt><dd>{t.pii_mode}</dd>
          <dt>Injection guardrail</dt><dd>{t.injection_mode}</dd>
          <dt>Created</dt><dd>{when(t.created_at)}</dd>
        </dl>
      </div>

      <h2>API keys</h2>
      <div className="table-wrap">
        <table>
          <thead><tr><th>Prefix</th><th>Label</th><th>Created</th><th>Status</th></tr></thead>
          <tbody>
            {d.keys.map((k) => (
              <tr key={k.id}>
                <td className="mono">{k.key_prefix}…</td>
                <td>{k.label ?? "–"}</td>
                <td>{when(k.created_at)}</td>
                <td>{k.revoked_at ? <Badge tone="bad">revoked</Badge> : <Badge tone="ok">active</Badge>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h2>Daily usage</h2>
      {d.daily.length === 0 ? (
        <div className="empty">No traffic in the last 14 days.</div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Day (UTC)</th><th className="num">Requests</th><th className="num">Cache hits</th><th className="num">Spend</th><th className="num">Saved</th></tr></thead>
            <tbody>
              {[...d.daily].reverse().map((r) => (
                <tr key={r.day}>
                  <td>{r.day.slice(0, 10)}</td>
                  <td className="num">{int(r.requests)}</td>
                  <td className="num">{int(r.cache_hits)}</td>
                  <td className="num">{usd(r.cost_usd)}</td>
                  <td className="num">{usd(r.saved_usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
