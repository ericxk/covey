import { API_PREFIX, API_VERSION, HUB_WRITE_OPS } from '@v2/shared';

export function App() {
  return (
    <main className="min-h-screen p-6" data-api-prefix={API_PREFIX} data-api-version={API_VERSION}>
      <h1 className="text-lg font-semibold">Covey</h1>
      <p className="mt-2 text-sm text-[var(--v2-muted)]">
        API v{API_VERSION} · {HUB_WRITE_OPS.length} ops
      </p>
    </main>
  );
}
