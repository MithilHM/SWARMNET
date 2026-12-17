import type { AttackMode, NoveltyBenchmark, NoveltyState, RunRef, ScenarioPreset, Snapshot } from "../types";

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options?.headers || {}) },
  });
  if (!res.ok) {
    let message = `HTTP ${res.status}: ${res.statusText}`;
    try {
      const body = await res.json();
      if (body && body.detail) message = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      // not JSON; keep the status line
    }
    throw new Error(message);
  }
  return (await res.json()) as T;
}

/** Control actions. Their effects arrive through the event stream, not the responses. */
export const ApiClient = {
  scenarios: () => request<{ presets: ScenarioPreset[] }>("/api/scenarios"),
  snapshot: () => request<Snapshot>("/api/session"),
  selectScenario: (presetId: string, seed?: number) =>
    request<RunRef>("/api/session/select", {
      method: "POST",
      body: JSON.stringify(seed != null ? { preset_id: presetId, seed } : { preset_id: presetId }),
    }),
  play: (seed?: number, presetId?: string) =>
    request<RunRef>("/api/session/play", {
      method: "POST",
      body: JSON.stringify({
        ...(seed != null ? { seed } : {}),
        ...(presetId != null ? { preset_id: presetId } : {}),
      }),
    }),
  solve: () => request<Record<string, unknown>>("/api/session/solve", { method: "POST" }),
  sever: (satelliteId: string) =>
    request<Record<string, unknown>>("/api/session/sever", {
      method: "POST",
      body: JSON.stringify({ satellite_id: satelliteId }),
    }),
  reset: () => request<RunRef>("/api/session/reset", { method: "POST" }),
  configureNovelty: (cfg: { secondary_fade?: number; attack_mode?: AttackMode }) =>
    request<NoveltyState>("/api/session/novelty/config", {
      method: "POST",
      body: JSON.stringify(cfg),
    }),
  noveltyBenchmark: (count = 20, secondaryFade = 0.45, attackMode: AttackMode = "grey_hole_tamper") =>
    request<NoveltyBenchmark>(
      `/api/session/novelty/benchmark?count=${count}&secondary_fade=${secondaryFade}&attack_mode=${attackMode}`,
    ),
  noveltyBenchmarkCsvUrl: (count = 20, secondaryFade = 0.45, attackMode: AttackMode = "grey_hole_tamper") =>
    `/api/session/novelty/benchmark?count=${count}&secondary_fade=${secondaryFade}&attack_mode=${attackMode}&format=csv`,
  streamUrl: "/api/session/stream",
  exportUrl: "/api/session/export",
};
