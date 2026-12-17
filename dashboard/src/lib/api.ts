import "server-only";

// All gateway calls happen on the server so the admin token never reaches the browser.
const BASE = (process.env.GATEWAY_URL || "http://localhost:8080").replace(/\/$/, "");
const TOKEN = process.env.GATEKEEPER_ADMIN_TOKEN || "";

export async function api<T>(path: string): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    headers: { Authorization: `Bearer ${TOKEN}` },
    cache: "no-store",
  });
  if (!res.ok) {
    const body = await res.text();
    throw new Error(`Gateway ${path} -> ${res.status}: ${body.slice(0, 200)}`);
  }
  return (await res.json()) as T;
}

export const JAEGER_URL = process.env.NEXT_PUBLIC_JAEGER_URL || "http://localhost:16686";
