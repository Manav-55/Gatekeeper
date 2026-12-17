import Link from "next/link";
import { api } from "@/lib/api";
import { int, pct, usd } from "@/lib/format";
import type { Tenant } from "@/lib/types";
import { Badge, BudgetBar, ErrorBox } from "@/components/ui";

export const dynamic = "force-dynamic";

export default async function TenantsPage() {
  let tenants: Tenant[];
  try {
    tenants = await api<Tenant[]>("/admin/tenants");
  } catch (e) {
    return <ErrorBox error={e} />;
  }

  return (
    <>
      <h1>Tenants</h1>
      <p className="sub">Month-to-date usage per tenant (UTC month).</p>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Tenant</th><th>Status</th><th>Routing</th><th className="num">Rate limit</th>
              <th style={{ minWidth: 170 }}>Budget used</th><th className="num">Requests</th>
              <th className="num">Cache hit rate</th><th className="num">Saved</th>
            </tr>
          </thead>
          <tbody>
            {tenants.map((t) => {
              const spent = t.cost_month_usd ?? 0;
              const reqs = t.requests_month ?? 0;
              return (
                <tr key={t.id}>
                  <td><Link href={`/tenants/${t.slug}`}><strong>{t.slug}</strong></Link><div className="sub" style={{ margin: 0 }}>{t.name}</div></td>
                  <td><Badge tone={t.status === "active" ? "ok" : "warn"}>{t.status}</Badge></td>
                  <td>{t.routing_policy}</td>
                  <td className="num">{int(t.rpm_limit)}/min</td>
                  <td>
                    {usd(spent)} {t.monthly_budget_usd === null ? "" : <>of {usd(t.monthly_budget_usd)}</>}
                    <BudgetBar spent={spent} budget={t.monthly_budget_usd} />
                  </td>
                  <td className="num">{int(reqs)}</td>
                  <td className="num">{pct(((t.cache_hits_month ?? 0) / Math.max(1, reqs)) * 100)}</td>
                  <td className="num">{usd(t.saved_month_usd ?? 0)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}
