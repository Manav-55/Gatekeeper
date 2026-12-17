import Link from "next/link";
import { api } from "@/lib/api";
import { int, ms, pct, usd } from "@/lib/format";
import type { Overview } from "@/lib/types";
import TimeSeries from "@/components/TimeSeries";
import { ErrorBox, Kpi, RangePills } from "@/components/ui";

export const dynamic = "force-dynamic";

export default async function OverviewPage({ searchParams }: { searchParams: Promise<{ hours?: string }> }) {
  const { hours: raw } = await searchParams;
  const hours = Math.min(720, Math.max(1, Number(raw) || 24));

  let data: Overview;
  try {
    data = await api<Overview>(`/admin/overview?hours=${hours}`);
  } catch (e) {
    return <ErrorBox error={e} />;
  }
  const t = data.totals;

  return (
    <>
      <div className="row">
        <div>
          <h1>Overview</h1>
          <p className="sub">All tenants, last {hours < 24 ? `${hours} hours` : `${hours / 24} days`}.</p>
        </div>
        <RangePills base="/" hours={hours} />
      </div>

      <div className="grid">
        <Kpi label="Requests" value={int(t.requests)} note={`${int(t.ok)} ok · ${int(t.errors)} errors · ${int(t.throttled)} throttled · ${int(t.blocked)} blocked`} />
        <Kpi label="Cache hit rate" value={pct(t.cache_hit_rate * 100)} note={`${int(t.cache_hits)} of ${int(t.ok)} successful requests`} />
        <Kpi label="Spend" value={usd(t.cost_usd)} note={`${int(t.prompt_tokens + t.completion_tokens)} tokens`} />
        <Kpi label="Saved by cache" value={usd(t.saved_usd)} note={`${pct(t.cost_reduction_pct)} cost reduction`} tone={t.saved_usd > 0 ? "good" : undefined} />
        <Kpi label="Gateway overhead p50" value={ms(t.overhead_p50_ms)} note={`p95 ${ms(t.overhead_p95_ms)} (cache misses)`} />
        <Kpi label="End-to-end latency p50" value={ms(t.latency_p50_ms)} note={`p95 ${ms(t.latency_p95_ms)}`} />
        <Kpi label="Cache-hit latency p50" value={ms(t.hit_latency_p50_ms)} note={`p95 ${ms(t.hit_latency_p95_ms)}`} />
        <Kpi label="Failovers" value={int(t.failovers)} note="requests served by a fallback model" tone={t.failovers > 0 ? "bad" : undefined} />
      </div>

      <h2>Requests over time</h2>
      <div className="card">
        <TimeSeries points={data.series} bucketSeconds={data.bucket_seconds} />
      </div>

      <h2>By model</h2>
      {data.by_model.length === 0 ? (
        <div className="empty">No successful requests yet.</div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Model</th><th className="num">Requests</th><th className="num">Spend</th><th className="num">Avg latency</th></tr>
            </thead>
            <tbody>
              {data.by_model.map((m) => (
                <tr key={m.model}>
                  <td className="mono">{m.model}</td>
                  <td className="num">{int(m.requests)}</td>
                  <td className="num">{usd(m.cost_usd)}</td>
                  <td className="num">{ms(m.avg_latency_ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <h2>By tenant</h2>
      {data.by_tenant.length === 0 ? (
        <div className="empty">No successful requests yet.</div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Tenant</th><th className="num">Requests</th><th className="num">Cache hit rate</th><th className="num">Tokens</th><th className="num">Spend</th><th className="num">Saved</th></tr>
            </thead>
            <tbody>
              {data.by_tenant.map((r) => (
                <tr key={r.tenant}>
                  <td><Link href={`/tenants/${r.tenant}`}>{r.tenant}</Link></td>
                  <td className="num">{int(r.requests)}</td>
                  <td className="num">{pct((r.cache_hits / Math.max(1, r.requests)) * 100)}</td>
                  <td className="num">{int(r.tokens)}</td>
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
