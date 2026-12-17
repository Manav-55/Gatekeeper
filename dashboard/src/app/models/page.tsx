import { api } from "@/lib/api";
import { int, ms } from "@/lib/format";
import type { ModelState } from "@/lib/types";
import { Badge, ErrorBox } from "@/components/ui";

export const dynamic = "force-dynamic";

export default async function ModelsPage() {
  let models: ModelState[];
  try {
    models = await api<ModelState[]>("/admin/models");
  } catch (e) {
    return <ErrorBox error={e} />;
  }

  return (
    <>
      <h1>Models</h1>
      <p className="sub">Live routing state of this gateway process: circuit breakers and measured latency. Resets when the gateway restarts.</p>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Model</th><th>Provider</th><th>Tier</th><th className="num">Quality</th><th className="num">Context</th>
              <th className="num">$ / M in</th><th className="num">$ / M out</th><th>Breaker</th><th className="num">Latency (EWMA)</th>
              <th className="num">OK</th><th className="num">Errors</th><th>Last error</th>
            </tr>
          </thead>
          <tbody>
            {models.map((m) => (
              <tr key={m.id}>
                <td className="mono">{m.id}</td>
                <td>{m.provider}</td>
                <td>{m.tier}</td>
                <td className="num">{m.quality}/5</td>
                <td className="num">{int(m.context_window)}</td>
                <td className="num">{m.price_in_per_mtok}</td>
                <td className="num">{m.price_out_per_mtok}</td>
                <td><Badge tone={m.breaker === "closed" ? "ok" : m.breaker === "half_open" ? "warn" : "bad"}>{m.breaker}</Badge></td>
                <td className="num">{ms(m.ewma_latency_ms)}</td>
                <td className="num">{int(m.ok)}</td>
                <td className="num">{int(m.errors)}</td>
                <td className="mono">{m.last_error ?? ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
