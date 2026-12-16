"""Unit tests for Option 2 (Erasure-Coded Swarm), Option 3 (Zero-Trust Defense),
and the 5-layer network header inspector."""

from app.simulation.flow_engine import FlowEngine
from app.simulation.novelty_engine import (
    build_packet_headers_snapshot,
    run_erasure_comparison,
    run_novelty_benchmark,
    run_zero_trust_comparison,
)
from app.simulation.scenario_generator import generate_scenario


def test_erasure_coded_swarm_saves_bundles_under_correlated_fade():
    scen = generate_scenario(42)
    res = run_erasure_comparison(scen, [], None, secondary_fade=0.55)
    assert res is not None
    assert res["k_threshold"] == 3 and res["n_total"] == 5
    then_dr = res["then_single_relay"]["delivery_ratio"]
    now_dr = res["now_erasure_coded"]["delivery_ratio"]
    assert now_dr >= then_dr
    assert now_dr == 1.0
    assert res["now_erasure_coded"]["shards_sent"] > 0
    assert len(res["sample_bundles"]) > 0
    assert len(res["sample_bundles"][0]["shards"]) == 5


def test_zero_trust_quarantines_rogue_relay_and_rescues_packets():
    scen = generate_scenario(42)
    for mode in ("grey_hole_tamper", "black_hole", "rf_jamming"):
        res = run_zero_trust_comparison(scen, [], None, attack_mode=mode)
        assert res is not None
        assert res["quarantined"] is True
        assert res["time_to_quarantine_ms"] is not None
        assert res["now_zero_trust"]["delivery_ratio"] >= res["then_blind_custody"]["delivery_ratio"]
        assert res["now_zero_trust"]["delivery_ratio"] > 0.9
        if mode == "grey_hole_tamper":
            assert res["now_zero_trust"]["tampered_blocked"] >= 0
        assert any(r["status"] == "quarantined" for r in res["trust_matrix"])


def test_headers_snapshot_contains_five_layers():
    eng = FlowEngine(generate_scenario(7))
    eng.start("RUN-HDR")
    for _ in range(15):
        eng.step()
    snap = build_packet_headers_snapshot(eng)
    assert snap["live"] is True
    assert len(snap["layers"]) == 5
    assert sum(1 for layer in snap["layers"] if layer["modified"]) == 4


def test_novelty_benchmark_aggregates_multiple_seeds():
    bench = run_novelty_benchmark(base_seed=0, count=5, secondary_fade=0.5, attack_mode="black_hole")
    assert bench["seeds_evaluated"] == 5
    assert bench["erasure_summary"]["mean_now_dr"] >= bench["erasure_summary"]["mean_then_dr"]
    assert bench["zero_trust_summary"]["mean_now_dr"] > bench["zero_trust_summary"]["mean_then_dr"]
