import { useState } from "react";
import { DownloadSimple, Flask, ShieldCheck, ShareNetwork, Stack } from "@phosphor-icons/react";
import { ApiClient } from "../../api/client";
import { useSession } from "../../app/session";
import { Chip, EmptyState } from "../../components/ui";
import { formatMs, formatNumber, formatPercent } from "../../lib/format";
import type { AttackMode, ErasureComparison, NoveltyBenchmark, PacketHeadersSnapshot, ZeroTrustComparison } from "../../types";

type NoveltySection = "erasure" | "zero_trust" | "headers";

const ATTACK_MODES: Array<{ key: AttackMode; label: string }> = [
  { key: "grey_hole_tamper", label: "Grey-Hole + Tamper" },
  { key: "black_hole", label: "Black-Hole (100% Drop)" },
  { key: "rf_jamming", label: "RF Jamming (80% Loss)" },
];

export function NoveltyView() {
  const { state } = useSession();
  const [section, setSection] = useState<NoveltySection>("erasure");
  const [busy, setBusy] = useState(false);
  const [benchmark, setBenchmark] = useState<NoveltyBenchmark | null>(null);
  const [benchLoading, setBenchLoading] = useState(false);

  if (!state) return <EmptyState title="Connecting…" />;
  const novelty = state.novelty;
  if (!novelty) {
    return <EmptyState title="Novelty telemetry unavailable" body="Waiting for backend session snapshot." />;
  }

  const updateFade = async (fade: number) => {
    setBusy(true);
    try {
      await ApiClient.configureNovelty({ secondary_fade: fade });
    } finally {
      setBusy(false);
    }
  };

  const updateAttack = async (mode: AttackMode) => {
    setBusy(true);
    try {
      await ApiClient.configureNovelty({ attack_mode: mode });
    } finally {
      setBusy(false);
    }
  };

  const runBatchBenchmark = async () => {
    setBenchLoading(true);
    try {
      const res = await ApiClient.noveltyBenchmark(
        20,
        novelty.config.secondary_fade,
        novelty.config.attack_mode,
      );
      setBenchmark(res);
    } finally {
      setBenchLoading(false);
    }
  };

  return (
    <div className="stack tab-scroll scroll-area">
      <div className="novelty-pills" role="group" aria-label="Novelty views">
        <button
          type="button"
          className="novelty-pill"
          aria-pressed={section === "erasure"}
          onClick={() => setSection("erasure")}
        >
          <ShareNetwork size={13} style={{ display: "inline", verticalAlign: "-2px", marginRight: 5 }} />
          Erasure Swarm
        </button>
        <button
          type="button"
          className="novelty-pill"
          aria-pressed={section === "zero_trust"}
          onClick={() => setSection("zero_trust")}
        >
          <ShieldCheck size={13} style={{ display: "inline", verticalAlign: "-2px", marginRight: 5 }} />
          Zero-Trust Defense
        </button>
        <button
          type="button"
          className="novelty-pill"
          aria-pressed={section === "headers"}
          onClick={() => setSection("headers")}
        >
          <Stack size={13} style={{ display: "inline", verticalAlign: "-2px", marginRight: 5 }} />
          5-Layer Headers
        </button>
      </div>

      {section === "erasure" ? (
        <ErasureSection
          data={novelty.erasure}
          fade={novelty.config.secondary_fade}
          busy={busy}
          onChangeFade={updateFade}
        />
      ) : section === "zero_trust" ? (
        <ZeroTrustSection
          data={novelty.zero_trust}
          attackMode={novelty.config.attack_mode}
          busy={busy}
          onChangeAttack={updateAttack}
        />
      ) : (
        <HeadersSection headers={novelty.headers} />
      )}

      <section className="novelty-card" aria-labelledby="novelty-research-bench">
        <div className="row">
          <strong id="novelty-research-bench" className="section-title">
            Research Multi-Seed Benchmark (20 Seeds)
          </strong>
          <span className="grow" />
          <button type="button" className="btn btn-sm" onClick={() => void runBatchBenchmark()} disabled={benchLoading}>
            <Flask size={13} aria-hidden="true" />
            {benchLoading ? "Running…" : "Run 20-Seed Sweep"}
          </button>
          <a
            className="btn btn-sm"
            href={ApiClient.noveltyBenchmarkCsvUrl(20)}
            download
          >
            <DownloadSimple size={13} aria-hidden="true" />
            CSV
          </a>
        </div>

        {benchmark ? (
          <div className="novelty-kpi-grid">
            <div className="novelty-kpi" data-tone="ok">
              <span className="tiny muted">Erasure · Mean DR (Then → Now)</span>
              <span className="novelty-kpi-val">
                {formatPercent(benchmark.erasure_summary.mean_then_dr)} → {formatPercent(benchmark.erasure_summary.mean_now_dr)}
              </span>
              <span className="tiny muted">{benchmark.erasure_summary.total_bundles_saved} bundles saved</span>
            </div>
            <div className="novelty-kpi" data-tone="ok">
              <span className="tiny muted">Zero-Trust · Mean DR (Then → Now)</span>
              <span className="novelty-kpi-val">
                {formatPercent(benchmark.zero_trust_summary.mean_then_dr)} → {formatPercent(benchmark.zero_trust_summary.mean_now_dr)}
              </span>
              <span className="tiny muted">{benchmark.zero_trust_summary.total_packets_rescued} packets rescued</span>
            </div>
            <div className="novelty-kpi" data-tone="warn">
              <span className="tiny muted">Tampered Blocked / TTQ</span>
              <span className="novelty-kpi-val">{benchmark.zero_trust_summary.total_tampered_blocked}</span>
              <span className="tiny muted">
                Mean quarantine {formatMs(benchmark.zero_trust_summary.mean_time_to_quarantine_ms)}
              </span>
            </div>
          </div>
        ) : (
          <p className="tiny muted">
            Run a deterministic 20-seed sweep with the current fade ({Math.round(novelty.config.secondary_fade * 100)}%) and attack mode (
            {novelty.config.attack_mode}) for exportable research metrics.
          </p>
        )}
      </section>
    </div>
  );
}

function ErasureSection({
  data,
  fade,
  busy,
  onChangeFade,
}: {
  data: ErasureComparison | null;
  fade: number;
  busy: boolean;
  onChangeFade: (fade: number) => void;
}) {
  if (!data) {
    return (
      <EmptyState
        title="Waiting for anomaly"
        body="Press Play to trigger a downlink fault. Once detected, Erasure Swarm simulates correlated secondary relay fading (Then: 1-path DTN vs Now: k-of-n coded multi-path)."
      />
    );
  }

  const then = data.then_single_relay;
  const now = data.now_erasure_coded;
  const tailCut = data.delta.tail_latency_cut_ms;

  return (
    <div className="stack-sm">
      <div className="novelty-card">
        <div className="row">
          <span className="tiny muted">
            Correlated fade on primary relay <b className="mono">{data.primary_relay}</b>:{" "}
            <b className="mono">{Math.round(fade * 100)}%</b> (rel {formatNumber(data.primary_faded_reliability, 2)})
          </span>
          <span className="grow" />
          <label className="tiny muted" htmlFor="fade-slider">
            Fade stress
          </label>
          <input
            id="fade-slider"
            type="range"
            min={0.1}
            max={0.8}
            step={0.05}
            value={fade}
            disabled={busy}
            onChange={(e) => void onChangeFade(Number(e.target.value))}
          />
        </div>

        <div className="novelty-kpi-grid">
          <div className="novelty-kpi" data-tone="ok">
            <span className="tiny muted">Bundles Saved</span>
            <span className="novelty-kpi-val">+{data.delta.bundles_saved}</span>
            <span className="tiny muted">From dual-fade loss</span>
          </div>
          <div className="novelty-kpi" data-tone="ok">
            <span className="tiny muted">Delivery Gain</span>
            <span className="novelty-kpi-val">+{formatPercent(data.delta.delivery_gain)}</span>
            <span className="tiny muted">
              {formatPercent(then.delivery_ratio)} → {formatPercent(now.delivery_ratio)}
            </span>
          </div>
          <div className="novelty-kpi" data-tone={tailCut >= 0 ? "ok" : "warn"}>
            <span className="tiny muted">P95 Tail Latency Cut</span>
            <span className="novelty-kpi-val">{tailCut >= 0 ? `−${formatMs(tailCut)}` : formatMs(Math.abs(tailCut))}</span>
            <span className="tiny muted">
              {formatMs(then.p95_latency_ms)} → {formatMs(now.p95_latency_ms)}
            </span>
          </div>
        </div>

        <div className="novelty-then-now">
          <div className="novelty-pane" data-tone="then">
            <div className="novelty-pane-head">
              <span>Then · Single Relay</span>
              <Chip tone="critical">{formatPercent(then.delivery_ratio)}</Chip>
            </div>
            <div className="novelty-bar-track">
              <div className="novelty-bar-fill" data-tone="then" style={{ width: `${Math.round(then.delivery_ratio * 100)}%` }} />
            </div>
            <span className="tiny muted">
              {then.delivered}/{then.total} delivered · {then.dropped} dropped · {then.retransmissions} retries
            </span>
            <span className="tiny mono">
              Mean {formatMs(then.mean_latency_ms)} · P95 {formatMs(then.p95_latency_ms)}
            </span>
          </div>

          <div className="novelty-pane" data-tone="now">
            <div className="novelty-pane-head">
              <span>
                Now · {data.k_threshold}-of-{data.n_total} Coded Swarm
              </span>
              <Chip tone="active">{formatPercent(now.delivery_ratio)}</Chip>
            </div>
            <div className="novelty-bar-track">
              <div className="novelty-bar-fill" data-tone="now" style={{ width: `${Math.round(now.delivery_ratio * 100)}%` }} />
            </div>
            <span className="tiny muted">
              {now.delivered}/{now.total} decoded · {now.shards_delivered}/{now.shards_sent} shards landed
            </span>
            <span className="tiny mono">
              Mean {formatMs(now.mean_latency_ms)} · P95 {formatMs(now.p95_latency_ms)}
            </span>
          </div>
        </div>

        <ShardTopologySvg data={data} />

        <div className="stack-sm">
          <span className="section-title">Ground Decoder Assembly (first {data.sample_bundles.length} DTN bundles)</span>
          {data.sample_bundles.map((bundle) => (
            <div key={bundle.packet_id} className="shard-row">
              <span className="mono">{bundle.packet_id}</span>
              <div className="shard-slots" aria-label={`Shards for ${bundle.packet_id}`}>
                {bundle.shards.map((s) => (
                  <span
                    key={s.shard_id}
                    className="shard-slot"
                    data-state={s.status === "lost" ? "lost" : s.used_for_decode ? "used" : "extra"}
                    title={`Shard ${s.shard_index} via ${s.relay_id}: ${s.status}${s.arrival_ms != null ? ` (${s.arrival_ms} ms)` : ""}`}
                  >
                    S{s.shard_index}
                  </span>
                ))}
              </div>
              <Chip tone={bundle.now_decoded ? "active" : "critical"}>
                {bundle.now_decoded ? `${bundle.shards_arrived}/${bundle.n_total} Decoded` : "Failed"}
              </Chip>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

function ShardTopologySvg({ data }: { data: ErasureComparison }) {
  return (
    <svg viewBox="0 0 420 112" width="100%" height="112" role="img" aria-label="Dual-path erasure-coded shard split">
      <rect x="1" y="1" width="418" height="110" rx="6" fill="var(--surface)" stroke="var(--line)" />
      {/* Paths */}
      <path d="M 74 56 Q 150 22 225 28" fill="none" stroke="var(--state-degraded)" strokeWidth="2" strokeDasharray="4 3" />
      <path d="M 225 28 Q 305 28 354 56" fill="none" stroke="var(--state-critical)" strokeWidth="2" strokeDasharray="4 3" />
      <path d="M 74 56 Q 150 90 225 84" fill="none" stroke="var(--state-active)" strokeWidth="2.5" />
      <path d="M 225 84 Q 305 84 354 56" fill="none" stroke="var(--state-active)" strokeWidth="2.5" />
      {/* Labels */}
      <text x="148" y="18" fontSize="9" fill="var(--ink-muted)" textAnchor="middle">
        S2, S4 (Faded {Math.round(data.secondary_fade * 100)}%)
      </text>
      <text x="148" y="102" fontSize="9" fill="var(--state-active)" textAnchor="middle">
        S1, S3, S5 (Healthy ISL)
      </text>
      {/* Nodes */}
      <g>
        <rect x="14" y="42" width="60" height="28" rx="4" fill="var(--accent-soft)" stroke="var(--accent)" />
        <text x="44" y="59" fontSize="10" fontWeight="600" fill="var(--accent-ink)" textAnchor="middle">
          {data.affected_satellite}
        </text>
      </g>
      <g>
        <rect x="188" y="14" width="74" height="26" rx="4" fill="var(--state-degraded-soft)" stroke="var(--state-degraded)" />
        <text x="225" y="30" fontSize="9.5" fontWeight="600" fill="var(--ink)" textAnchor="middle">
          {data.primary_relay} (fade)
        </text>
      </g>
      <g>
        <rect x="188" y="70" width="74" height="26" rx="4" fill="var(--state-active-soft)" stroke="var(--state-active)" />
        <text x="225" y="86" fontSize="9.5" fontWeight="600" fill="var(--state-active)" textAnchor="middle">
          {data.secondary_relay}
        </text>
      </g>
      <g>
        <rect x="342" y="40" width="66" height="32" rx="4" fill="var(--surface-raised)" stroke="var(--line-strong)" />
        <text x="375" y="54" fontSize="9.5" fontWeight="600" fill="var(--ink)" textAnchor="middle">
          Decoder
        </text>
        <text x="375" y="65" fontSize="8.5" fill="var(--state-active)" textAnchor="middle">
          any {data.k_threshold}/{data.n_total}
        </text>
      </g>
    </svg>
  );
}

function ZeroTrustSection({
  data,
  attackMode,
  busy,
  onChangeAttack,
}: {
  data: ZeroTrustComparison | null;
  attackMode: AttackMode;
  busy: boolean;
  onChangeAttack: (mode: AttackMode) => void;
}) {
  if (!data) {
    return (
      <EmptyState
        title="Waiting for anomaly"
        body="Press Play to trigger a downlink fault. Once detected, Zero-Trust Defense evaluates a compromised/jammed relay (Then: Blind Custody vs Now: Zero-Trust HMAC + Auto-Quarantine)."
      />
    );
  }

  const then = data.then_blind_custody;
  const now = data.now_zero_trust;

  return (
    <div className="stack-sm">
      <div className="novelty-card">
        <div className="row">
          <span className="tiny muted">Threat Scenario:</span>
          <div className="novelty-pills">
            {ATTACK_MODES.map((m) => (
              <button
                key={m.key}
                type="button"
                className="novelty-pill"
                aria-pressed={attackMode === m.key}
                disabled={busy}
                onClick={() => void onChangeAttack(m.key)}
              >
                {m.label}
              </button>
            ))}
          </div>
        </div>

        <div className="novelty-kpi-grid">
          <div className="novelty-kpi" data-tone="ok">
            <span className="tiny muted">Packets Rescued</span>
            <span className="novelty-kpi-val">+{data.delta.packets_rescued}</span>
            <span className="tiny muted">
              {formatPercent(then.delivery_ratio)} → {formatPercent(now.delivery_ratio)} clean
            </span>
          </div>
          <div className="novelty-kpi" data-tone="warn">
            <span className="tiny muted">Tampered Blocked</span>
            <span className="novelty-kpi-val">{now.tampered_blocked}</span>
            <span className="tiny muted">BSB HMAC-SHA256</span>
          </div>
          <div className="novelty-kpi" data-tone={data.quarantined ? "crit" : "ok"}>
            <span className="tiny muted">Time to Quarantine</span>
            <span className="novelty-kpi-val">{data.time_to_quarantine_ms != null ? formatMs(data.time_to_quarantine_ms) : "—"}</span>
            <span className="tiny muted">
              {data.rogue_satellite_id} → {data.backup_relay_id ?? "none"}
            </span>
          </div>
        </div>

        <div className="novelty-then-now">
          <div className="novelty-pane" data-tone="then">
            <div className="novelty-pane-head">
              <span>Then · Blind Custody</span>
              <Chip tone="critical">{formatPercent(then.delivery_ratio)}</Chip>
            </div>
            <div className="novelty-bar-track">
              <div className="novelty-bar-fill" data-tone="then" style={{ width: `${Math.round(then.delivery_ratio * 100)}%` }} />
            </div>
            <span className="tiny muted">
              {then.clean_delivered}/{then.total} clean · {then.dropped_by_attack} dropped · {then.corrupted_accepted} corrupted
            </span>
          </div>

          <div className="novelty-pane" data-tone="now">
            <div className="novelty-pane-head">
              <span>Now · Zero-Trust</span>
              <Chip tone="active">{formatPercent(now.delivery_ratio)}</Chip>
            </div>
            <div className="novelty-bar-track">
              <div className="novelty-bar-fill" data-tone="now" style={{ width: `${Math.round(now.delivery_ratio * 100)}%` }} />
            </div>
            <span className="tiny muted">
              {now.clean_delivered}/{now.total} clean · {now.rerouted_via_honest} rerouted via {data.backup_relay_id ?? "backup"}
            </span>
          </div>
        </div>

        <TrustDecaySvg data={data} />

        <div className="stack-sm">
          <span className="section-title">Live Satellite Trust Matrix (Threshold &lt; {data.quarantine_threshold.toFixed(2)})</span>
          {data.trust_matrix.map((row) => (
            <div key={row.satellite_id} className="trust-row" data-status={row.status}>
              <span className="mono cell-strong">{row.satellite_id}</span>
              <div className="novelty-bar-track">
                <div
                  className="novelty-bar-fill"
                  data-tone={row.status === "quarantined" ? "then" : "now"}
                  style={{ width: `${Math.round(row.trust_score * 100)}%` }}
                />
              </div>
              <span className="row-tight">
                <span className="mono">{row.trust_score.toFixed(2)}</span>
                <Chip tone={row.status === "quarantined" ? "critical" : row.status === "trusted_relay" ? "active" : "muted"}>
                  {row.status === "quarantined"
                    ? "QUARANTINED"
                    : row.status === "trusted_relay"
                      ? "TRUSTED RELAY"
                      : row.status === "source_dtn"
                        ? "SOURCE"
                        : "OK"}
                </Chip>
              </span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

function TrustDecaySvg({ data }: { data: ZeroTrustComparison }) {
  const pts = data.trust_timeline;
  if (pts.length < 2) return null;
  const w = 420;
  const h = 92;
  const padX = 24;
  const padY = 12;
  const innerW = w - padX * 2;
  const innerH = h - padY * 2;
  const toX = (idx: number) => padX + (idx / (pts.length - 1)) * innerW;
  const toY = (val: number) => padY + (1 - Math.max(0, Math.min(1, val))) * innerH;
  const threshY = toY(data.quarantine_threshold);
  const roguePath = pts.map((p, i) => `${i === 0 ? "M" : "L"} ${toX(i).toFixed(1)} ${toY(p.rogue_trust).toFixed(1)}`).join(" ");

  return (
    <svg viewBox={`0 0 ${w} ${h}`} width="100%" height={h} role="img" aria-label="Rogue relay trust decay curve">
      <rect x="1" y="1" width={w - 2} height={h - 2} rx="6" fill="var(--surface)" stroke="var(--line)" />
      <line x1={padX} y1={threshY} x2={w - padX} y2={threshY} stroke="var(--state-critical)" strokeDasharray="4 3" strokeWidth="1" />
      <text x={w - padX} y={threshY - 3} fontSize="8.5" fill="var(--state-critical)" textAnchor="end">
        Quarantine ({data.quarantine_threshold.toFixed(2)})
      </text>
      <path d={roguePath} fill="none" stroke="var(--state-critical)" strokeWidth="2.2" />
      {pts.map((p, i) => (
        <circle key={p.event + i} cx={toX(i)} cy={toY(p.rogue_trust)} r="3" fill="var(--state-critical)" />
      ))}
      <text x={padX} y={padY + 8} fontSize="8.5" fill="var(--ink-muted)">
        {data.rogue_satellite_id} Trust Trajectory
      </text>
    </svg>
  );
}

function HeadersSection({ headers }: { headers: PacketHeadersSnapshot }) {
  const [expanded, setExpanded] = useState<number>(1);
  return (
    <div className="stack-sm">
      <div className="row">
        <span className="section-title">5-Layer Modified Header Stack</span>
        <span className="grow" />
        <Chip tone={headers.live ? "active" : "muted"}>
          {headers.live ? `Live: ${headers.sample_packet_id}` : `Template: ${headers.sample_packet_id}`}
        </Chip>
      </div>
      <div className="header-stack">
        {headers.layers.map((layer, index) => (
          <button
            key={layer.layer}
            type="button"
            className="header-layer"
            data-modified={layer.modified ? "true" : "false"}
            aria-expanded={expanded === index}
            onClick={() => setExpanded(index)}
          >
            <div className="spread">
              <strong style={{ fontSize: "var(--text-sm)" }}>{layer.layer}</strong>
              <Chip tone={layer.modified ? "active" : "muted"}>{layer.modified ? "Modified" : "Standard"}</Chip>
            </div>
            <div className="header-layer-compare">
              <div className="header-box">
                <div className="tiny muted">Standard TCP/IP</div>
                <div className="mono">{layer.standard_header}</div>
              </div>
              <div className="header-box" data-kind="swarmnet">
                <div className="tiny muted">SWARMNET Header</div>
                <div className="mono">{layer.swarmnet_header}</div>
              </div>
            </div>
            {expanded === index ? <p className="tiny muted">{layer.novel_aspect}</p> : null}
          </button>
        ))}
      </div>
    </div>
  );
}
