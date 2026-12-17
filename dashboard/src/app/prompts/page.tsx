import { api } from "@/lib/api";
import { when } from "@/lib/format";
import type { PromptRow } from "@/lib/types";
import { Badge, ErrorBox } from "@/components/ui";

export const dynamic = "force-dynamic";

export default async function PromptsPage() {
  let prompts: PromptRow[];
  try {
    prompts = await api<PromptRow[]>("/admin/prompts");
  } catch (e) {
    return <ErrorBox error={e} />;
  }

  return (
    <>
      <h1>Prompt releases</h1>
      <p className="sub">Versions published by the eval-gated pipeline after a merge. The active version is what <code>gatekeeper.prompt</code> resolves to.</p>
      {prompts.length === 0 ? (
        <div className="empty">No prompts published yet. Run <code>python scripts/bootstrap_demo.py</code> or merge a prompt change.</div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Tenant</th><th>Prompt</th><th>Version</th><th>State</th><th>Published</th><th>Source</th><th>Content</th></tr></thead>
            <tbody>
              {prompts.map((p) => (
                <tr key={`${p.tenant}/${p.name}/${p.version}`}>
                  <td>{p.tenant}</td>
                  <td className="mono">{p.name}</td>
                  <td>v{p.version}</td>
                  <td>{p.is_active ? <Badge tone="ok">active</Badge> : <Badge>inactive</Badge>}</td>
                  <td>{when(p.created_at)}</td>
                  <td className="mono">{p.note ?? "–"}</td>
                  <td>
                    <details>
                      <summary className="mono">{p.content_hash}</summary>
                      <pre className="block">{p.system_template ? `[system]\n${p.system_template}\n\n` : ""}[user]{"\n"}{p.user_template}{"\n\n"}params: {JSON.stringify(p.params)}</pre>
                    </details>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}
