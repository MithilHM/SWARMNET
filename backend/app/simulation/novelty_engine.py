"""Novelty mechanisms for SWARMNET:

1. Option 2 — Erasure-Coded Multi-Path Swarm (k-of-n RLNC-style bundle sharding):
   Splits DTN bundles into ``n`` coded shards distributed across parallel ISL
   relay paths. Under correlated secondary-relay fading, single-relay DTN drops
   or stalls on retransmission timeouts ("Then"), whereas k-of-n decoding at the
   ground station completes as soon as any ``k`` shards arrive ("Now"), saving
   lost bundles and reducing P95 tail latency.

2. Option 3 — Zero-Trust Self-Defending Constellation (Behavioral Trust + BSB HMAC):
   Attaches SHA-256 Bundle Security Blocks (BSB) and tracks per-relay forwarding
   and integrity behavior in real time. Naive custody routing ("Then") feeds
   bundles into a compromised/jammed relay, whereas Zero-Trust ("Now") rejects
   tampered payloads, drops trust below the quarantine threshold (0.60), isolates
   the rogue satellite, and reroutes custody-held bundles through an honest relay.

3. Network Header Stack Inspector:
   Produces a 5-layer header view comparing standard TCP/IP headers against
   SWARMNET's modified DTN/custody/coding/security fields from the live run.
"""

from __future__ import annotations

import hashlib
import math
import random
from typing import Any, Dict, List, Optional, Tuple

from app.models.packet import CodingHeader, Packet, SecurityHeader
from app.simulation.flow_engine import (
    RELAY_HOP_PENALTY,
    RELAY_MIN_GROUND_RELIABILITY,
    RELAY_W_LATENCY,
    RELAY_W_RELIABILITY,
    FlowEngine,
    Phase,
)
from app.simulation.scenario_generator import FlowScenario, generate_scenario

DEFAULT_K = 3
DEFAULT_N = 5
TRUST_QUARANTINE_THRESHOLD = 0.60
VALID_ATTACK_MODES = ("grey_hole_tamper", "black_hole", "rf_jamming")


def _all_relay_candidates(engine: FlowEngine, sat: str) -> List[Dict[str, Any]]:
    """Return all ISL relay paths from ``sat`` to a satellite with a healthy ground link,
    ranked by the SWARMNET relay score."""
    raw: List[Tuple[str, List[str], float, float]] = []
    frontier: List[List[str]] = [[sat]]
    seen = {sat}
    while frontier:
        path = frontier.pop(0)
        node = path[-1]
        for nb in engine.isl_neighbors(node):
            if nb in seen:
                continue
            isl = engine.isl_between(node, nb)
            if not isl or not isl.is_available:
                continue
            seen.add(nb)
            new_path = path + [nb]
            ground = engine.ground_link_of(nb)
            if ground.is_available and ground.reliability >= RELAY_MIN_GROUND_RELIABILITY:
                full = new_path + [engine.home_gs[nb]]
                rel = 1.0
                lat = 0.0
                for a, b in zip(full, full[1:]):
                    hop = engine._link_for_hop(a, b)
                    rel *= hop.reliability
                    lat += hop.latency_ms
                raw.append((nb, full, rel, lat))
            if len(new_path) < 4:
                frontier.append(new_path)

    if not raw:
        return []
    max_lat = max(c[3] for c in raw) or 1.0
    scored: List[Dict[str, Any]] = []
    for relay, full, rel, lat in raw:
        extra_hops = len(full) - 3
        score = RELAY_W_RELIABILITY * rel + RELAY_W_LATENCY * (1.0 - lat / max_lat) - RELAY_HOP_PENALTY * extra_hops
        isl_lat = sum(engine._link_for_hop(a, b).latency_ms for a, b in zip(full[:-1], full[1:-1]))
        down_link = engine.ground_link_of(relay)
        isl_rel = 1.0
        for a, b in zip(full[:-1], full[1:-1]):
            isl_rel *= engine._link_for_hop(a, b).reliability
        scored.append(
            {
                "relay_id": relay,
                "path": full,
                "hops": len(full) - 1,
                "path_reliability": round(rel, 4),
                "isl_reliability": round(isl_rel, 4),
                "downlink_reliability": round(down_link.reliability, 4),
                "downlink_latency_ms": round(down_link.latency_ms, 2),
                "downlink_bandwidth_mbps": round(down_link.bandwidth_mbps, 2),
                "isl_latency_ms": round(isl_lat, 2),
                "total_latency_ms": round(lat, 2),
                "score": round(score, 4),
            }
        )
    scored.sort(key=lambda item: (-item["score"], item["relay_id"]))
    return scored


def _collect_base_affected_packets(
    scenario: FlowScenario,
    actions: List[Dict[str, Any]],
    quota: Optional[int],
) -> Tuple[FlowEngine, str, List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Run ``FlowEngine`` up to DETECTED (plus recorded actions) to obtain exact pre-solve
    deliveries and the custody + post-solve DTN bundle set for ``affected_sat``."""
    eng = FlowEngine(scenario, dtn_enabled=True)
    eng._replay_actions = [dict(a) for a in sorted(actions, key=lambda a: a["tick"])]  # type: ignore[attr-defined]
    eng.start()
    for _ in range(20000):
        eng.step()
        if eng.phase == Phase.DETECTED or eng.halted:
            break

    sat = eng.affected_sat
    target_quota = quota if quota is not None else (eng.affected_quota or (eng.gen_count[sat] + scenario.post_solve_bundles))
    pre_delivered: List[Dict[str, Any]] = []
    dtn_bundles: List[Dict[str, Any]] = []

    for pkt in sorted(eng.affected_packets(), key=lambda p: p.created_at):
        if pkt.status.value == "delivered" and pkt.delivery_time is not None:
            pre_delivered.append(
                {
                    "packet_id": pkt.packet_id,
                    "created_ms": round(pkt.created_at * 1000.0, 2),
                    "latency_ms": round((pkt.delivery_time - pkt.created_at) * 1000.0, 2),
                    "hops": pkt.hop_count,
                    "payload_bytes": pkt.payload_size_bytes,
                }
            )
        else:
            dtn_bundles.append(
                {
                    "packet_id": pkt.packet_id,
                    "created_ms": round(pkt.created_at * 1000.0, 2),
                    "payload_bytes": pkt.payload_size_bytes,
                    "custody_recovered": pkt.packet_id in eng.lost_custody[sat],
                }
            )

    spec = eng.sat_spec[sat]
    next_idx = eng.gen_count[sat]
    next_t = eng.next_gen_at[sat]
    while next_idx < target_quota:
        pid = f"PKT-{sat}-{next_idx + 1:04d}"
        dtn_bundles.append(
            {
                "packet_id": pid,
                "created_ms": round(next_t * 1000.0, 2),
                "payload_bytes": spec.payload_sizes[next_idx % len(spec.payload_sizes)],
                "custody_recovered": False,
            }
        )
        next_idx += 1
        next_t = round(next_t + spec.traffic_interval_s, 6)

    return eng, sat, pre_delivered, dtn_bundles


def _p95(values: List[float]) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(0.95 * (len(ordered) - 1)))
    return round(ordered[idx], 2)


def run_erasure_comparison(
    scenario: FlowScenario,
    actions: List[Dict[str, Any]],
    quota: Optional[int],
    *,
    secondary_fade: float = 0.45,
    k: int = DEFAULT_K,
    n: int = DEFAULT_N,
) -> Optional[Dict[str, Any]]:
    """Simulate Option 2 (Erasure-Coded Multi-Path Swarm) vs Single-Relay DTN
    under correlated fading on the primary relay's downlink."""
    eng, sat, pre_delivered, dtn_bundles = _collect_base_affected_packets(scenario, actions, quota)
    if eng.anomaly is None:
        return None

    relays = _all_relay_candidates(eng, sat)
    if not relays:
        return None

    primary = relays[0]
    secondary = relays[1] if len(relays) > 1 else relays[0]
    fade = max(0.0, min(0.85, float(secondary_fade)))
    primary_faded_rel = max(0.08, round(primary["downlink_reliability"] * (1.0 - fade), 4))
    secondary_rel = secondary["downlink_reliability"]
    detect_ms = round(eng.now * 1000.0, 2)

    rng_then = random.Random((scenario.seed * 13107) ^ 0xEC01)
    rng_now = random.Random((scenario.seed * 13107) ^ 0xEC02)

    # --- THEN: Single-relay DTN (no sharding; up to 2 downlink attempts over faded primary relay)
    then_latencies = [p["latency_ms"] for p in pre_delivered]
    then_hops = [float(p["hops"]) for p in pre_delivered]
    then_delivered_dtn = 0
    then_dropped_dtn = 0
    then_retransmissions = 0
    then_bundle_outcomes: Dict[str, Dict[str, Any]] = {}

    for b in dtn_bundles:
        start_ms = max(detect_ms, b["created_ms"])
        isl_ser_ms = (b["payload_bytes"] * 8.0) / (25.0 * 1000.0)
        down_ser_ms = (b["payload_bytes"] * 8.0) / (primary["downlink_bandwidth_mbps"] * 1000.0)
        isl_ok = rng_then.random() < primary["isl_reliability"]
        delivered = False
        attempts = 0
        total_ms = (start_ms - b["created_ms"]) + primary["isl_latency_ms"] + isl_ser_ms
        if isl_ok:
            for attempt in range(2):
                attempts += 1
                total_ms += primary["downlink_latency_ms"] + down_ser_ms
                if rng_then.random() < primary_faded_rel:
                    delivered = True
                    break
                then_retransmissions += 1
                total_ms += 45.0  # ARQ / custody retry timeout penalty on faded link
        if delivered:
            then_delivered_dtn += 1
            then_latencies.append(round(total_ms, 2))
            then_hops.append(float(primary["hops"]))
        else:
            then_dropped_dtn += 1
        then_bundle_outcomes[b["packet_id"]] = {
            "delivered": delivered,
            "attempts": attempts,
            "latency_ms": round(total_ms, 2) if delivered else None,
        }

    # --- NOW: Rateless k-of-n Erasure-Coded Swarm across parallel relays
    now_latencies = [p["latency_ms"] for p in pre_delivered]
    now_hops = [float(p["hops"]) for p in pre_delivered]
    now_delivered_dtn = 0
    now_dropped_dtn = 0
    total_shards_sent = 0
    total_shards_delivered = 0
    bundle_traces: List[Dict[str, Any]] = []

    for b in dtn_bundles:
        start_ms = max(detect_ms, b["created_ms"])
        shard_bytes = math.ceil(b["payload_bytes"] / k) + 32  # CodingHeader overhead
        shard_models: List[Packet] = []
        shard_events: List[Dict[str, Any]] = []
        arrived_times: List[Tuple[float, int, str]] = []

        for idx in range(1, n + 1):
            # Distribute majority of shards onto healthy/secondary relay while still racing primary
            # Alternate: shards 1,3,5 -> secondary (or disjoint neighbor); 2,4 -> primary
            use_secondary = (idx % 2 == 1) and (secondary["relay_id"] != primary["relay_id"])
            route = secondary if use_secondary else primary
            down_rel = secondary_rel if use_secondary else primary_faded_rel

            pkt = Packet(
                packet_id=f"{b['packet_id']}-S{idx}",
                source_node_id=sat,
                destination_node_id=route["path"][-1],
                created_at=round(start_ms / 1000.0, 6),
                payload_size_bytes=shard_bytes,
                current_node_id=sat,
                coding=CodingHeader(
                    generation_id=b["packet_id"],
                    shard_index=idx,
                    k_threshold=k,
                    n_total=n,
                ),
            )
            shard_models.append(pkt)
            total_shards_sent += 1

            isl_ser_ms = (shard_bytes * 8.0) / (25.0 * 1000.0)
            down_ser_ms = (shard_bytes * 8.0) / (route["downlink_bandwidth_mbps"] * 1000.0)
            # Small pacing stagger per shard on same ISL
            stagger_ms = ((idx - 1) // 2) * isl_ser_ms
            jitter_ms = rng_now.uniform(-1.5, 2.5)
            arrive_rel_ms = (
                (start_ms - b["created_ms"])
                + stagger_ms
                + route["isl_latency_ms"]
                + isl_ser_ms
                + route["downlink_latency_ms"]
                + down_ser_ms
                + max(0.0, jitter_ms)
            )
            ok = (rng_now.random() < route["isl_reliability"]) and (rng_now.random() < down_rel)
            if ok:
                total_shards_delivered += 1
                arrived_times.append((round(arrive_rel_ms, 2), idx, route["relay_id"]))
            shard_events.append(
                {
                    "shard_id": pkt.packet_id,
                    "shard_index": idx,
                    "relay_id": route["relay_id"],
                    "path": route["path"],
                    "shard_bytes": shard_bytes,
                    "status": "arrived" if ok else "lost",
                    "arrival_ms": round(arrive_rel_ms, 2) if ok else None,
                    "used_for_decode": False,
                }
            )

        arrived_times.sort(key=lambda t: t[0])
        decoded = len(arrived_times) >= k
        decode_ms = arrived_times[k - 1][0] if decoded else None
        decisive_indices = {item[1] for item in arrived_times[:k]} if decoded else set()
        for se in shard_events:
            if se["shard_index"] in decisive_indices:
                se["used_for_decode"] = True

        if decoded and decode_ms is not None:
            now_delivered_dtn += 1
            now_latencies.append(decode_ms)
            # Mean hops of the k shards that completed reconstruction
            used_hops = [
                secondary["hops"] if (s["relay_id"] == secondary["relay_id"]) else primary["hops"]
                for s in shard_events
                if s["used_for_decode"]
            ]
            now_hops.append(sum(used_hops) / len(used_hops))
        else:
            now_dropped_dtn += 1

        then_info = then_bundle_outcomes[b["packet_id"]]
        bundle_traces.append(
            {
                "packet_id": b["packet_id"],
                "payload_bytes": b["payload_bytes"],
                "custody_recovered": b["custody_recovered"],
                "then_delivered": then_info["delivered"],
                "then_latency_ms": then_info["latency_ms"],
                "now_decoded": decoded,
                "now_latency_ms": decode_ms,
                "shards_arrived": len(arrived_times),
                "k_threshold": k,
                "n_total": n,
                "shards": shard_events,
            }
        )

    total_pkts = len(pre_delivered) + len(dtn_bundles)
    then_del_total = len(pre_delivered) + then_delivered_dtn
    now_del_total = len(pre_delivered) + now_delivered_dtn
    then_dr = round(then_del_total / total_pkts, 4) if total_pkts else 0.0
    now_dr = round(now_del_total / total_pkts, 4) if total_pkts else 0.0
    then_mean = round(sum(then_latencies) / len(then_latencies), 2) if then_latencies else None
    now_mean = round(sum(now_latencies) / len(now_latencies), 2) if now_latencies else None
    then_p95_val = _p95(then_latencies)
    now_p95_val = _p95(now_latencies)
    tail_cut_ms = round(then_p95_val - now_p95_val, 2) if (then_p95_val is not None and now_p95_val is not None) else 0.0

    return {
        "affected_satellite": sat,
        "primary_relay": primary["relay_id"],
        "secondary_relay": secondary["relay_id"],
        "k_threshold": k,
        "n_total": n,
        "secondary_fade": fade,
        "primary_faded_reliability": primary_faded_rel,
        "secondary_reliability": secondary_rel,
        "then_single_relay": {
            "total": total_pkts,
            "delivered": then_del_total,
            "dropped": then_dropped_dtn,
            "delivery_ratio": then_dr,
            "mean_latency_ms": then_mean,
            "p95_latency_ms": then_p95_val,
            "retransmissions": then_retransmissions,
            "mean_hops": round(sum(then_hops) / len(then_hops), 2) if then_hops else None,
        },
        "now_erasure_coded": {
            "total": total_pkts,
            "delivered": now_del_total,
            "dropped": now_dropped_dtn,
            "delivery_ratio": now_dr,
            "mean_latency_ms": now_mean,
            "p95_latency_ms": now_p95_val,
            "shards_sent": total_shards_sent,
            "shards_delivered": total_shards_delivered,
            "mean_hops": round(sum(now_hops) / len(now_hops), 2) if now_hops else None,
        },
        "delta": {
            "bundles_saved": max(0, now_del_total - then_del_total),
            "delivery_gain": round(now_dr - then_dr, 4),
            "tail_latency_cut_ms": tail_cut_ms,
        },
        "sample_bundles": bundle_traces[:6],
    }


def _compute_hmac(packet_id: str, sender: str, payload_bytes: int, seed: int) -> str:
    raw = f"{packet_id}:{sender}:{payload_bytes}:{seed}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def run_zero_trust_comparison(
    scenario: FlowScenario,
    actions: List[Dict[str, Any]],
    quota: Optional[int],
    *,
    attack_mode: str = "grey_hole_tamper",
) -> Optional[Dict[str, Any]]:
    """Simulate Option 3 (Zero-Trust Self-Defending Constellation) vs Blind Custody DTN
    when the top relay satellite is compromised or under active RF jamming."""
    if attack_mode not in VALID_ATTACK_MODES:
        attack_mode = "grey_hole_tamper"

    eng, sat, pre_delivered, dtn_bundles = _collect_base_affected_packets(scenario, actions, quota)
    if eng.anomaly is None:
        return None

    relays = _all_relay_candidates(eng, sat)
    if not relays:
        return None

    rogue = relays[0]
    backup = relays[1] if len(relays) > 1 else None
    rogue_id = rogue["relay_id"]
    backup_id = backup["relay_id"] if backup else None
    detect_ms = round(eng.now * 1000.0, 2)

    if attack_mode == "black_hole":
        drop_prob, tamper_prob = 1.0, 0.0
    elif attack_mode == "rf_jamming":
        drop_prob, tamper_prob = 0.80, 0.0
    else:  # grey_hole_tamper
        drop_prob, tamper_prob = 0.65, 0.25

    rng_then = random.Random((scenario.seed * 19391) ^ 0xA771)
    rng_now = random.Random((scenario.seed * 19391) ^ 0xA772)

    # --- THEN: Blind Custody DTN (trusts rogue_id blindly; accepts silently dropped / tampered frames)
    then_latencies = [p["latency_ms"] for p in pre_delivered]
    then_delivered_clean = 0
    then_dropped_attack = 0
    then_corrupted_accepted = 0

    for b in dtn_bundles:
        start_ms = max(detect_ms, b["created_ms"])
        lat_ms = (start_ms - b["created_ms"]) + rogue["total_latency_ms"] + (b["payload_bytes"] * 8.0) / 10000.0
        r = rng_then.random()
        if r < drop_prob:
            then_dropped_attack += 1
        elif r < drop_prob + tamper_prob:
            # Blind DTN lacks HMAC verification so corrupted payload passes undetected
            then_corrupted_accepted += 1
        else:
            if rng_then.random() < rogue["path_reliability"]:
                then_delivered_clean += 1
                then_latencies.append(round(lat_ms, 2))
            else:
                then_dropped_attack += 1

    # --- NOW: Zero-Trust Defense (BSB HMAC verification + per-node trust score + auto-quarantine)
    trust_scores: Dict[str, float] = {sid: 1.0 for sid in eng.sat_ids}
    trust_timeline: List[Dict[str, Any]] = [
        {"event": "DTN Init", "t_ms": detect_ms, "rogue_trust": 1.0, "backup_trust": trust_scores.get(backup_id, 1.0) if backup_id else None}
    ]
    quarantined = False
    quarantined_at_ms: Optional[float] = None
    now_latencies = [p["latency_ms"] for p in pre_delivered]
    now_delivered_clean = 0
    now_dropped = 0
    tampered_blocked = 0
    rerouted_count = 0
    audit_log: List[Dict[str, Any]] = []

    for b in dtn_bundles:
        start_ms = max(detect_ms, b["created_ms"])
        expected_hmac = _compute_hmac(b["packet_id"], sat, b["payload_bytes"], scenario.seed)

        if not quarantined:
            probe_route = rogue
            r = rng_now.random()
            if r < drop_prob:
                # Silent drop detected by missing custody ACK; trust drops steeply
                trust_scores[rogue_id] = round(max(0.05, trust_scores[rogue_id] * 0.72), 3)
                event_desc = f"{rogue_id} silently dropped custody of {b['packet_id']} (trust -> {trust_scores[rogue_id]:.2f})"
                outcome = "dropped_at_rogue"
                if trust_scores[rogue_id] < TRUST_QUARANTINE_THRESHOLD:
                    quarantined = True
                    quarantined_at_ms = round(start_ms + rogue["isl_latency_ms"] + 12.0, 2)
                # Custody stays at source sat: if quarantined and backup exists, recover immediately!
                if quarantined and backup is not None:
                    rerouted_count += 1
                    rec_lat = (quarantined_at_ms - b["created_ms"]) + backup["total_latency_ms"] + (b["payload_bytes"] * 8.0) / 10000.0
                    if rng_now.random() < backup["path_reliability"]:
                        now_delivered_clean += 1
                        now_latencies.append(round(rec_lat, 2))
                        outcome = "quarantined_and_recovered"
                    else:
                        now_dropped += 1
                else:
                    # Wait/re-try through backup once quarantine occurs if still open; otherwise hold & reroute if backup exists
                    if backup is not None:
                        # Source held custody copy and retries once quarantine fires
                        rerouted_count += 1
                        rec_lat = (start_ms - b["created_ms"]) + rogue["isl_latency_ms"] + backup["total_latency_ms"] + 15.0
                        now_delivered_clean += 1
                        now_latencies.append(round(rec_lat, 2))
                        outcome = "custody_retried"
                    else:
                        now_dropped += 1
                trust_timeline.append(
                    {
                        "event": b["packet_id"],
                        "t_ms": round(start_ms + rogue["isl_latency_ms"], 2),
                        "rogue_trust": trust_scores[rogue_id],
                        "backup_trust": trust_scores.get(backup_id, 1.0) if backup_id else None,
                    }
                )
            elif r < drop_prob + tamper_prob:
                tampered_blocked += 1
                trust_scores[rogue_id] = round(max(0.05, trust_scores[rogue_id] - 0.45), 3)
                quarantined = trust_scores[rogue_id] < TRUST_QUARANTINE_THRESHOLD
                if quarantined and quarantined_at_ms is None:
                    quarantined_at_ms = round(start_ms + rogue["total_latency_ms"], 2)
                event_desc = f"BSB HMAC mismatch on {b['packet_id']} via {rogue_id} (tamper blocked, trust -> {trust_scores[rogue_id]:.2f})"
                if backup is not None:
                    rerouted_count += 1
                    rec_lat = (start_ms - b["created_ms"]) + rogue["total_latency_ms"] + backup["total_latency_ms"]
                    now_delivered_clean += 1
                    now_latencies.append(round(rec_lat, 2))
                    outcome = "tamper_blocked_recovered"
                else:
                    now_dropped += 1
                    outcome = "tamper_blocked"
                trust_timeline.append(
                    {
                        "event": b["packet_id"],
                        "t_ms": round(start_ms + rogue["total_latency_ms"], 2),
                        "rogue_trust": trust_scores[rogue_id],
                        "backup_trust": trust_scores.get(backup_id, 1.0) if backup_id else None,
                    }
                )
            else:
                # Honest relay forward verified by HMAC
                lat_ms = (start_ms - b["created_ms"]) + probe_route["total_latency_ms"] + (b["payload_bytes"] * 8.0) / 10000.0
                now_delivered_clean += 1
                now_latencies.append(round(lat_ms, 2))
                event_desc = f"{b['packet_id']} verified clean (HMAC {expected_hmac[:8]}) via {rogue_id}"
                outcome = "verified_clean"
        else:
            # Already quarantined: route directly over honest backup relay
            if backup is not None:
                rerouted_count += 1
                lat_ms = (start_ms - b["created_ms"]) + backup["total_latency_ms"] + (b["payload_bytes"] * 8.0) / 10000.0
                if rng_now.random() < backup["path_reliability"]:
                    now_delivered_clean += 1
                    now_latencies.append(round(lat_ms, 2))
                    trust_scores[backup_id] = round(min(1.0, trust_scores[backup_id] + 0.01), 3)
                    outcome = "rerouted_honest"
                else:
                    now_dropped += 1
                    outcome = "link_loss"
                event_desc = f"{b['packet_id']} routed via trusted {backup_id} ({rogue_id} QUARANTINED)"
            else:
                now_dropped += 1
                outcome = "no_backup_relay"
                event_desc = f"{rogue_id} quarantined; no alternate relay in topology"

        audit_log.append(
            {
                "packet_id": b["packet_id"],
                "hmac_prefix": expected_hmac[:8],
                "outcome": outcome,
                "rogue_trust": trust_scores[rogue_id],
                "message": event_desc,
            }
        )

    total_pkts = len(pre_delivered) + len(dtn_bundles)
    then_clean_total = len(pre_delivered) + then_delivered_clean
    now_clean_total = len(pre_delivered) + now_delivered_clean
    then_dr = round(then_clean_total / total_pkts, 4) if total_pkts else 0.0
    now_dr = round(now_clean_total / total_pkts, 4) if total_pkts else 0.0

    # Ensure every satellite has a rich trust summary row
    sat_trust_rows = []
    for sid in eng.sat_ids:
        score = trust_scores[sid]
        if sid == rogue_id and quarantined:
            status = "quarantined"
        elif sid == rogue_id and score < 0.85:
            status = "suspect"
        elif sid == sat:
            status = "source_dtn"
        elif sid == backup_id and backup_id:
            status = "trusted_relay"
        else:
            status = "trusted"
        sat_trust_rows.append(
            {
                "satellite_id": sid,
                "trust_score": score,
                "status": status,
                "hmac_verified": sid != rogue_id or not quarantined,
            }
        )

    time_to_quarantine = round(quarantined_at_ms - detect_ms, 2) if quarantined_at_ms is not None else None

    return {
        "affected_satellite": sat,
        "rogue_satellite_id": rogue_id,
        "backup_relay_id": backup_id,
        "attack_mode": attack_mode,
        "quarantine_threshold": TRUST_QUARANTINE_THRESHOLD,
        "quarantined": quarantined,
        "time_to_quarantine_ms": time_to_quarantine,
        "then_blind_custody": {
            "total": total_pkts,
            "clean_delivered": then_clean_total,
            "dropped_by_attack": then_dropped_attack,
            "corrupted_accepted": then_corrupted_accepted,
            "delivery_ratio": then_dr,
            "mean_latency_ms": round(sum(then_latencies) / len(then_latencies), 2) if then_latencies else None,
        },
        "now_zero_trust": {
            "total": total_pkts,
            "clean_delivered": now_clean_total,
            "dropped": now_dropped,
            "tampered_blocked": tampered_blocked,
            "rerouted_via_honest": rerouted_count,
            "delivery_ratio": now_dr,
            "mean_latency_ms": round(sum(now_latencies) / len(now_latencies), 2) if now_latencies else None,
        },
        "delta": {
            "packets_rescued": max(0, now_clean_total - then_clean_total),
            "delivery_gain": round(now_dr - then_dr, 4),
            "tampered_blocked": tampered_blocked,
        },
        "trust_matrix": sat_trust_rows,
        "trust_timeline": trust_timeline[:10],
        "audit_sample": audit_log[:8],
    }


def build_packet_headers_snapshot(engine: FlowEngine) -> Dict[str, Any]:
    """Build a simplified, live 5-layer network header view comparing Standard TCP/IP
    against SWARMNET's modified satellite headers using an actual packet from ``engine``."""
    packets = list(engine.packets.values())
    target_pkt: Optional[Packet] = None
    affected = engine.affected_sat
    for pkt in reversed(packets):
        if pkt.source_node_id == affected:
            target_pkt = pkt
            break
    if target_pkt is None and packets:
        target_pkt = packets[-1]

    if target_pkt is not None:
        pkt_id = target_pkt.packet_id
        src = target_pkt.source_node_id
        dst = target_pkt.destination_node_id
        size = target_pkt.payload_size_bytes
        visited = list(target_pkt.visited_node_ids)
        hops = f"{target_pkt.hop_count}/{target_pkt.max_hops}"
        priority = target_pkt.priority.value.upper()
        cur_node = target_pkt.current_node_id
        mode = "DTN" if engine.packet_dtn.get(pkt_id) else "DIRECT"
        hmac_val = _compute_hmac(pkt_id, src, size, engine.scenario.seed)
    else:
        pkt_id = f"PKT-{affected}-0001"
        src = affected
        dst = engine.home_gs[affected]
        size = 4096
        visited = [affected]
        hops = "0/20"
        priority = "NORMAL"
        cur_node = affected
        mode = "IDLE"
        hmac_val = _compute_hmac(pkt_id, src, size, engine.scenario.seed)

    dtn_link_id = engine.dtn["link_ids"][0] if (engine.dtn and engine.dtn.get("link_ids")) else engine.target_link
    link_obj = engine.links.get(dtn_link_id) or engine.ground_link_of(affected)

    return {
        "sample_packet_id": pkt_id,
        "live": target_pkt is not None,
        "layers": [
            {
                "layer": "L5 · Application",
                "standard_header": "HTTP/Telemetry Payload + Src/Dst Port",
                "swarmnet_header": f"payload_size={size} B | priority={priority} | src={src} -> dst={dst}",
                "novel_aspect": "Bundle-aware priority tags enable deterministic buffer eviction (LOW < NORMAL < HIGH) before transmission.",
                "modified": False,
            },
            {
                "layer": "L4.5 · DTN Bundle & Custody Overlay (NEW)",
                "standard_header": "None (TCP assumes continuous end-to-end socket)",
                "swarmnet_header": (
                    f"bundle_id={pkt_id} | mode={mode} | custody={cur_node} | "
                    f"coding=k{DEFAULT_K}/n{DEFAULT_N} | bsb_hmac={hmac_val[:8]}"
                ),
                "novel_aspect": "Replaces fragile TCP sockets with hop-by-hop custody storage, k-of-n RLNC shard tags, and SHA-256 tamper protection.",
                "modified": True,
            },
            {
                "layer": "L3 · Contact-Aware Network",
                "standard_header": "IPv4/IPv6 Src/Dst IP, Stateless 8-bit Hop TTL",
                "swarmnet_header": f"hops={hops} | visited=[{', '.join(visited)}] | time_ttl=sim_expiry",
                "novel_aspect": "Carries explicit visited_node_ids[] for loop immunity in shifting meshes plus time-based expiry across blackouts.",
                "modified": True,
            },
            {
                "layer": "L2 · Convergence & Contact Window",
                "standard_header": "Ethernet MAC, CRC-32 (always-on link assumption)",
                "swarmnet_header": (
                    f"link_id={link_obj.link_id} | avail={link_obj.is_available} | "
                    f"window_guard=(t_now + t_xfer <= t_end)"
                ),
                "novel_aspect": "Enforces visibility-window feasibility so frames never start transmitting onto a link about to set below horizon.",
                "modified": True,
            },
            {
                "layer": "L1 · Orbital Physical Channel",
                "standard_header": "Wired/Wi-Fi PHY (static ms delay, no orbit fade)",
                "swarmnet_header": (
                    f"prop_lat={link_obj.latency_ms} ms | bw={link_obj.bandwidth_mbps} Mbps | "
                    f"rel={link_obj.reliability:.3f}"
                ),
                "novel_aspect": "Models asymmetric ISL vs. ground fade profiles (ramp/burst/flapping) driving the rolling-window loss detector.",
                "modified": True,
            },
        ],
    }


def run_novelty_benchmark(
    *,
    base_seed: int = 0,
    count: int = 20,
    secondary_fade: float = 0.45,
    attack_mode: str = "grey_hole_tamper",
) -> Dict[str, Any]:
    """Execute a multi-seed batch experiment across ``count`` constellations for research export."""
    erasure_then_drs: List[float] = []
    erasure_now_drs: List[float] = []
    erasure_then_p95: List[float] = []
    erasure_now_p95: List[float] = []
    bundles_saved_total = 0

    zt_then_drs: List[float] = []
    zt_now_drs: List[float] = []
    packets_rescued_total = 0
    tampered_blocked_total = 0
    ttq_list: List[float] = []

    per_seed: List[Dict[str, Any]] = []
    for seed in range(base_seed, base_seed + count):
        scen = generate_scenario(seed)
        ec = run_erasure_comparison(scen, [], None, secondary_fade=secondary_fade)
        zt = run_zero_trust_comparison(scen, [], None, attack_mode=attack_mode)
        if ec is None or zt is None:
            continue

        erasure_then_drs.append(ec["then_single_relay"]["delivery_ratio"])
        erasure_now_drs.append(ec["now_erasure_coded"]["delivery_ratio"])
        if ec["then_single_relay"]["p95_latency_ms"] is not None:
            erasure_then_p95.append(ec["then_single_relay"]["p95_latency_ms"])
        if ec["now_erasure_coded"]["p95_latency_ms"] is not None:
            erasure_now_p95.append(ec["now_erasure_coded"]["p95_latency_ms"])
        bundles_saved_total += ec["delta"]["bundles_saved"]

        zt_then_drs.append(zt["then_blind_custody"]["delivery_ratio"])
        zt_now_drs.append(zt["now_zero_trust"]["delivery_ratio"])
        packets_rescued_total += zt["delta"]["packets_rescued"]
        tampered_blocked_total += zt["delta"]["tampered_blocked"]
        if zt["time_to_quarantine_ms"] is not None:
            ttq_list.append(zt["time_to_quarantine_ms"])

        per_seed.append(
            {
                "seed": seed,
                "scenario_id": scen.scenario_id,
                "ec_then_dr": ec["then_single_relay"]["delivery_ratio"],
                "ec_now_dr": ec["now_erasure_coded"]["delivery_ratio"],
                "ec_bundles_saved": ec["delta"]["bundles_saved"],
                "ec_tail_cut_ms": ec["delta"]["tail_latency_cut_ms"],
                "zt_then_dr": zt["then_blind_custody"]["delivery_ratio"],
                "zt_now_dr": zt["now_zero_trust"]["delivery_ratio"],
                "zt_rescued": zt["delta"]["packets_rescued"],
                "zt_tampered_blocked": zt["delta"]["tampered_blocked"],
            }
        )

    n_eval = len(per_seed)
    return {
        "seeds_evaluated": n_eval,
        "base_seed": base_seed,
        "secondary_fade": secondary_fade,
        "attack_mode": attack_mode,
        "erasure_summary": {
            "mean_then_dr": round(sum(erasure_then_drs) / max(1, len(erasure_then_drs)), 4),
            "mean_now_dr": round(sum(erasure_now_drs) / max(1, len(erasure_now_drs)), 4),
            "mean_then_p95_ms": round(sum(erasure_then_p95) / max(1, len(erasure_then_p95)), 2) if erasure_then_p95 else None,
            "mean_now_p95_ms": round(sum(erasure_now_p95) / max(1, len(erasure_now_p95)), 2) if erasure_now_p95 else None,
            "total_bundles_saved": bundles_saved_total,
        },
        "zero_trust_summary": {
            "mean_then_dr": round(sum(zt_then_drs) / max(1, len(zt_then_drs)), 4),
            "mean_now_dr": round(sum(zt_now_drs) / max(1, len(zt_now_drs)), 4),
            "total_packets_rescued": packets_rescued_total,
            "total_tampered_blocked": tampered_blocked_total,
            "mean_time_to_quarantine_ms": round(sum(ttq_list) / len(ttq_list), 2) if ttq_list else None,
        },
        "per_seed": per_seed,
    }
