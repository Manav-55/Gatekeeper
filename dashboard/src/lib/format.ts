export function usd(n: number | null | undefined): string {
  if (n === null || n === undefined) return "–";
  if (n === 0) return "$0";
  if (Math.abs(n) < 0.01) return `$${n.toFixed(6)}`;
  return `$${n.toFixed(n < 100 ? 4 : 2)}`;
}

export function ms(n: number | null | undefined): string {
  if (n === null || n === undefined) return "–";
  return n < 10 ? `${n.toFixed(2)} ms` : n < 1000 ? `${n.toFixed(0)} ms` : `${(n / 1000).toFixed(2)} s`;
}

export function pct(n: number | null | undefined, digits = 1): string {
  if (n === null || n === undefined) return "–";
  return `${n.toFixed(digits)}%`;
}

export function int(n: number | null | undefined): string {
  if (n === null || n === undefined) return "–";
  return n.toLocaleString("en-US");
}

export function when(iso: string): string {
  const d = new Date(iso);
  return d.toISOString().replace("T", " ").slice(0, 19) + "Z";
}

export function shortId(id: string): string {
  return id.slice(0, 8);
}

export function statusTone(status: string): "ok" | "warn" | "bad" | "muted" {
  if (status === "ok") return "ok";
  if (status === "rate_limited" || status === "budget_exceeded" || status === "blocked") return "warn";
  if (status === "error") return "bad";
  return "muted";
}
