import Link from "next/link";
import { JAEGER_URL, api } from "@/lib/api";
import { int, ms, statusTone, usd, when } from "@/lib/format";
import type { RequestDetail } from "@/lib/types";
import { Badge, ErrorBox, Waterfall } from "@/components/ui";

export const dynamic = "force-dynamic";

export default async function TraceDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  let d: RequestDetail;
  try {
    d = await api<RequestDetail>(`/admin/requests/${encodeURIComponent(id)}`);
  } catch (e) {
    return <ErrorBox error={e} />;
  }
  const r = d.request;
  const spans = r.timeline ?? [];

  return (
    <>
      <p><Link href="/traces">← All traces</Link></p>
      <div className="row">
        <div>
          <h1>Request <span className="mono">{r.id.slice(0, 8)}</span> <Badge tone={statusTone(r.status)}>{r.status}</Badge></h1>
          <p className="sub">{when(r.created_at)} · tenant <strong>{r.tenant}</strong></p>
        </div>
        {r.trace_id ? (
          <a className="pill" href={`${JAEGER_URL}/trace/${r.trace_id}`} target="_blank" rel="noreferrer">Open in Jaeger ↗</a>
        ) : null}
      </div>

      <div className="card">
        <dl className="kv">
          <dt>Model requested</dt><dd className="mono">{r.model_requested ?? "–"}</dd>
          <dt>Model used</dt><dd className="mono">{r.model_used ?? "–"} {r.provider ? <Badge tone="info">{r.provider}</Badge> : null} {r.fallback_from ? <Badge tone="warn">failover from {r.fallback_from}</Badge> : null}</dd>
          <dt>Routing</dt><dd>{r.route_reason ?? "–"} {r.task_type ? <>· task <strong>{r.task_type}</strong></> : null}</dd>
          <dt>Cache</dt><dd>{r.cache_hit ? <Badge tone="ok">hit (similarity {r.cache_similarity?.toFixed(3)})</Badge> : "miss / not eligible"}</dd>
          <dt>Tokens</dt><dd>{int(r.prompt_tokens)} in · {int(r.completion_tokens)} out</dd>
          <dt>Cost</dt><dd>{usd(r.cost_usd)}{r.cost_saved_usd > 0 ? <> · saved {usd(r.cost_saved_usd)}</> : null}</dd>
          <dt>Latency</dt><dd>{ms(r.latency_ms)} total · {ms(r.upstream_ms)} upstream · <strong>{ms(r.gateway_overhead_ms)} gateway overhead</strong></dd>
          <dt>Prompt template</dt><dd>{r.prompt_name ? `${r.prompt_name} v${r.prompt_version}` : "–"}</dd>
          <dt>Streaming</dt><dd>{r.stream ? "yes" : "no"}</dd>
          {r.error ? (<><dt>Error</dt><dd className="mono" style={{ color: "var(--bad)" }}>{r.error}</dd></>) : null}
        </dl>
      </div>

      <h2>Span timeline</h2>
      {spans.length ? <Waterfall spans={spans} totalMs={r.latency_ms ?? 0} /> : <div className="empty">No timeline recorded.</div>}

      {r.attempts && r.attempts.length > 0 ? (
        <>
          <h2>Upstream attempts</h2>
          <div className="table-wrap">
            <table>
              <thead><tr><th>#</th><th>Model</th><th>Outcome</th><th className="num">Time</th><th>Detail</th></tr></thead>
              <tbody>
                {r.attempts.map((a, i) => (
                  <tr key={i}>
                    <td>{i + 1}</td>
                    <td className="mono">{a.model}</td>
                    <td><Badge tone={a.outcome === "ok" ? "ok" : a.outcome === "skipped_breaker" ? "warn" : "bad"}>{a.outcome}</Badge></td>
                    <td className="num">{ms(a.ms)}</td>
                    <td className="mono">{a.error ?? ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}

      {d.guardrail_events.length > 0 ? (
        <>
          <h2>Guardrail events</h2>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Kind</th><th>Action</th><th>Detail</th></tr></thead>
              <tbody>
                {d.guardrail_events.map((e, i) => (
                  <tr key={i}>
                    <td>{e.kind}</td>
                    <td><Badge tone={e.action === "blocked" ? "bad" : "warn"}>{e.action}</Badge></td>
                    <td className="mono">{JSON.stringify(e.detail)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}
    </>
  );
}
