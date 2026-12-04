import { useEffect, useState } from "react";

interface HealthResponse {
  status: string;
  db: string;
}

/**
 * Root application component displaying backend and database health status.
 *
 * @returns The root React element.
 */
export default function App() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    // probe FastAPI through the Vite dev proxy on initial mount
    fetch("/healthz")
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json() as Promise<HealthResponse>;
      })
      .then(setHealth)
      .catch((err: unknown) =>
        setError(err instanceof Error ? err.message : "unknown error"),
      );
  }, []);
  return (
    <main className="flex min-h-screen items-center justify-center bg-slate-950 p-6 text-slate-100">
      <div className="w-full max-w-sm rounded-2xl border border-slate-800 bg-slate-900 p-6 shadow-lg">
        <h1 className="text-2xl font-bold tracking-tight">Flip 7 Counter</h1>
        <p className="mt-1 text-sm text-slate-400">v0.1 dev skeleton</p>

        <div className="mt-5 rounded-xl bg-slate-950 p-4 text-sm">
          {error ? (
            <p className="text-rose-400">Backend unreachable: {error}</p>
          ) : health ? (
            <p className="text-emerald-400">
              API: {health.status} · DB: {health.db}
            </p>
          ) : (
            <p className="text-slate-400">Checking backend...</p>
          )}
        </div>
      </div>
    </main>
  );
}
