import type { SeriesPoint } from "@/lib/types";

// Dependency-free stacked bar chart: cache misses (blue) + cache hits (green) per time bucket.
export default function TimeSeries({ points, bucketSeconds }: { points: SeriesPoint[]; bucketSeconds: number }) {
  if (points.length === 0) {
    return <div className="empty">No requests in this window yet. Run <code>python scripts/smoke_test.py</code>.</div>;
  }
  const W = 860, H = 230, padL = 44, padR = 8, padT = 10, padB = 26;
  const innerW = W - padL - padR, innerH = H - padT - padB;
  const max = Math.max(...points.map((p) => p.requests), 1);
  const niceMax = Math.ceil(max / 5) * 5 || 5;
  const slot = innerW / points.length;
  const barW = Math.max(1, slot * 0.78);

  const label = (iso: string) => {
    const d = new Date(iso);
    const hh = String(d.getUTCHours()).padStart(2, "0"), mm = String(d.getUTCMinutes()).padStart(2, "0");
    return bucketSeconds >= 6 * 3600 ? `${d.getUTCMonth() + 1}/${d.getUTCDate()} ${hh}:00` : `${hh}:${mm}`;
  };
  const ticks = [0, 0.5, 1].map((f) => Math.round(niceMax * f));
  const labelIdx = Array.from(new Set([0, Math.floor((points.length - 1) / 2), points.length - 1]));

  return (
    <div>
      <svg className="chart" viewBox={`0 0 ${W} ${H}`} role="img" aria-label="Requests per time bucket, split into cache hits and misses">
        {ticks.map((t) => {
          const y = padT + innerH - (t / niceMax) * innerH;
          return (
            <g key={t}>
              <line className="grid-line" x1={padL} x2={W - padR} y1={y} y2={y} />
              <text x={padL - 6} y={y + 4} textAnchor="end">{t}</text>
            </g>
          );
        })}
        {points.map((p, i) => {
          const x = padL + i * slot + (slot - barW) / 2;
          const missH = ((p.requests - p.cache_hits) / niceMax) * innerH;
          const hitH = (p.cache_hits / niceMax) * innerH;
          const base = padT + innerH;
          return (
            <g key={p.bucket}>
              <title>{`${label(p.bucket)}: ${p.requests} requests, ${p.cache_hits} cache hits`}</title>
              <rect className="bar-miss" x={x} y={base - missH} width={barW} height={missH} rx={1.5} />
              <rect className="bar-hit" x={x} y={base - missH - hitH} width={barW} height={hitH} rx={1.5} />
            </g>
          );
        })}
        {labelIdx.map((i) => (
          <text key={i} x={padL + i * slot + slot / 2} y={H - 6} textAnchor={i === 0 ? "start" : i === points.length - 1 ? "end" : "middle"}>
            {label(points[i].bucket)}
          </text>
        ))}
      </svg>
      <div className="legend">
        <span><i style={{ background: "var(--accent)" }} />Upstream calls</span>
        <span><i style={{ background: "var(--good)" }} />Served from semantic cache</span>
      </div>
    </div>
  );
}
