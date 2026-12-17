import Link from "next/link";
import type { ReactNode } from "react";
import type { Span } from "@/lib/types";

export function Kpi({ label, value, note, tone }: { label: string; value: string; note?: string; tone?: "good" | "bad" }) {
  return (
    <div className={`card kpi ${tone ?? ""}`}>
      <div className="label">{label}</div>
      <div className="value">{value}</div>
      {note ? <div className="note">{note}</div> : null}
    </div>
  );
}

export function Badge({ children, tone }: { children: ReactNode; tone?: "ok" | "warn" | "bad" | "info" | "muted" }) {
  return <span className={`badge ${tone && tone !== "muted" ? tone : ""}`}>{children}</span>;
}

export function ErrorBox({ error }: { error: unknown }) {
  const message = error instanceof Error ? error.message : String(error);
  return (
    <div className="error-box">
      <strong>Could not load data from the gateway.</strong>
      <div className="mono" style={{ marginTop: 6 }}>{message}</div>
      <div style={{ marginTop: 6 }}>Is the stack running and is GATEKEEPER_ADMIN_TOKEN set for the dashboard?</div>
    </div>
  );
}

export function RangePills({ base, hours, options = [1, 6, 24, 72, 168] }: { base: string; hours: number; options?: number[] }) {
  const sep = base.includes("?") ? "&" : "?";
  return (
    <div className="pills" role="group" aria-label="Time range">
      {options.map((h) => (
        <Link key={h} className="pill" aria-current={h === hours ? "true" : undefined} href={`${base}${sep}hours=${h}`}>
          {h < 24 ? `${h}h` : `${h / 24}d`}
        </Link>
      ))}
    </div>
  );
}

export function BudgetBar({ spent, budget }: { spent: number; budget: number | null }) {
  if (budget === null) return <span className="sub">no budget cap</span>;
  const ratio = budget > 0 ? Math.min(1, spent / budget) : 1;
  const tone = ratio >= 1 ? "bad" : ratio >= 0.8 ? "warn" : "";
  return (
    <div>
      <div className={`bar ${tone}`} role="progressbar" aria-valuenow={Math.round(ratio * 100)} aria-valuemin={0} aria-valuemax={100}>
        <span style={{ width: `${ratio * 100}%` }} />
      </div>
    </div>
  );
}

const SPAN_CLASS = (name: string, err: boolean) => (err ? "err" : name.startsWith("upstream") ? "upstream" : "");

export function Waterfall({ spans, totalMs }: { spans: Span[]; totalMs: number }) {
  const end = Math.max(totalMs, ...spans.map((s) => s.start_ms + (s.dur_ms ?? 0)), 1);
  return (
    <div className="wf" role="table" aria-label="Request timeline">
      {spans.map((s, i) => {
        const dur = s.dur_ms ?? 0;
        const attrs = Object.entries(s.attrs)
          .filter(([k]) => k !== "error")
          .map(([k, v]) => `${k.replace(/^gatekeeper\./, "").replace(/^gen_ai\./, "")}=${v}`)
          .join("  ");
        const err = typeof s.attrs.error === "string";
        return (
          <div className="wf-row" role="row" key={`${s.name}-${i}`}>
            <div>
              <div className="wf-name">{s.name}</div>
            </div>
            <div>
              <div className="wf-track">
                <div
                  className={`wf-bar ${SPAN_CLASS(s.name, err)}`}
                  style={{ left: `${(s.start_ms / end) * 100}%`, width: `${Math.max(0.4, (dur / end) * 100)}%` }}
                />
              </div>
              {attrs || err ? (
                <div className="wf-attrs">
                  {attrs}
                  {err ? <span style={{ color: "var(--bad)" }}> error: {String(s.attrs.error)}</span> : null}
                </div>
              ) : null}
            </div>
            <div className="wf-dur">{dur < 10 ? dur.toFixed(2) : dur.toFixed(0)} ms</div>
          </div>
        );
      })}
    </div>
  );
}
