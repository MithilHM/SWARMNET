"""REST + server-sent-event API for the single shared simulation session.

Endpoints
---------
GET  /health                     liveness
GET  /api/session                full state snapshot (scenario, events, routing, comparison)
GET  /api/session/stream         SSE: snapshot on connect, then one frame per engine tick
POST /api/session/play           start a run of the staged random scenario (optional {"seed": n})
POST /api/session/solve          switch the affected satellite to DTN (only when DETECTED)
POST /api/session/sever          {"satellite_id": "SAT-02"} cut that satellite's ground link
POST /api/session/reset          back to IDLE with a freshly generated scenario
GET  /api/session/export         JSON export of the current run (config, events, metrics)
POST /api/agents/register        containerized agent registration
POST /api/agents/heartbeat       containerized agent heartbeat
GET  /api/agents                 registered agents
"""

from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.agents.registry import AgentRegistry
from app.simulation.flow_engine import SimulationActionError
from app.simulation.novelty_engine import run_novelty_benchmark
from app.simulation.scenario_generator import list_scenario_presets

router = APIRouter()
agent_registry = AgentRegistry()


def _session(request: Request):
    return request.app.state.session


class PlayRequest(BaseModel):
    seed: Optional[int] = Field(default=None, ge=0, le=2**31 - 1, description="Replay a specific seed.")
    preset_id: Optional[str] = Field(default=None, min_length=1, max_length=64, description="Scenario preset id.")


class SelectScenarioRequest(BaseModel):
    preset_id: str = Field(min_length=1, max_length=64)
    seed: Optional[int] = Field(default=None, ge=0, le=2**31 - 1)


class SeverRequest(BaseModel):
    satellite_id: str = Field(min_length=1, max_length=32)


class NoveltyConfigRequest(BaseModel):
    secondary_fade: Optional[float] = Field(default=None, ge=0.0, le=0.85)
    attack_mode: Optional[str] = Field(default=None)


class AgentRegisterRequest(BaseModel):
    node_id: str
    node_type: str
    url: str


class AgentHeartbeatRequest(BaseModel):
    node_id: str
    node_type: str
    uptime: float = 0.0
    buffer_used_bytes: int = 0


@router.get("/health")
def health_check():
    return {"status": "ok", "app": "SWARMNET", "version": "0.2.0"}


@router.get("/api/scenarios")
def get_scenarios():
    return {"presets": list_scenario_presets()}


@router.get("/api/session")
async def get_session(request: Request):
    return _session(request).snapshot()


@router.get("/api/session/stream")
async def stream_session(request: Request):
    session = _session(request)
    return StreamingResponse(
        session.stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/api/session/select")
async def select_scenario(request: Request, req: SelectScenarioRequest):
    try:
        return await _session(request).select_scenario(req.preset_id, seed=req.seed)
    except SimulationActionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/session/play")
async def play(request: Request, req: Optional[PlayRequest] = None):
    try:
        return await _session(request).play(
            seed=req.seed if req else None,
            preset_id=req.preset_id if req else None,
        )
    except SimulationActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/api/session/solve")
async def solve(request: Request):
    try:
        return await _session(request).solve()
    except SimulationActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/api/session/sever")
async def sever(request: Request, req: SeverRequest):
    try:
        return await _session(request).sever(req.satellite_id)
    except SimulationActionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/api/session/reset")
async def reset(request: Request):
    return await _session(request).reset()


@router.get("/api/session/export")
async def export(request: Request):
    import json

    session = _session(request)
    run_id = session.engine.run_id or "IDLE"
    return Response(
        content=json.dumps(session.export(), indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename={run_id}_export.json"},
    )


@router.post("/api/session/novelty/config")
async def configure_novelty(request: Request, req: NoveltyConfigRequest):
    return await _session(request).configure_novelty(
        secondary_fade=req.secondary_fade,
        attack_mode=req.attack_mode,
    )


@router.get("/api/session/novelty/benchmark")
async def novelty_benchmark(
    request: Request,
    base_seed: int = 0,
    count: int = 20,
    secondary_fade: Optional[float] = None,
    attack_mode: Optional[str] = None,
    format: str = "json",
):
    import csv
    import io
    import json

    session = _session(request)
    bounded_count = max(1, min(100, count))
    fade = session.novelty_secondary_fade if secondary_fade is None else max(0.0, min(0.85, secondary_fade))
    mode = session.novelty_attack_mode if attack_mode is None else attack_mode
    result = run_novelty_benchmark(
        base_seed=max(0, base_seed),
        count=bounded_count,
        secondary_fade=fade,
        attack_mode=mode,
    )
    if format.lower() == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "seed",
            "scenario_id",
            "ec_then_dr",
            "ec_now_dr",
            "ec_bundles_saved",
            "ec_tail_cut_ms",
            "zt_then_dr",
            "zt_now_dr",
            "zt_rescued",
            "zt_tampered_blocked",
        ])
        for row in result["per_seed"]:
            writer.writerow([
                row["seed"],
                row["scenario_id"],
                row["ec_then_dr"],
                row["ec_now_dr"],
                row["ec_bundles_saved"],
                row["ec_tail_cut_ms"],
                row["zt_then_dr"],
                row["zt_now_dr"],
                row["zt_rescued"],
                row["zt_tampered_blocked"],
            ])
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename=swarmnet_novelty_benchmark_{bounded_count}seeds.csv"},
        )
    return Response(
        content=json.dumps(result, indent=2),
        media_type="application/json",
    )


@router.post("/api/agents/register")
def register_agent(req: AgentRegisterRequest):
    return agent_registry.register(node_id=req.node_id, node_type=req.node_type, url=req.url)


@router.post("/api/agents/heartbeat")
def heartbeat_agent(req: AgentHeartbeatRequest):
    return agent_registry.heartbeat(
        node_id=req.node_id, node_type=req.node_type, uptime=req.uptime, buffer_used_bytes=req.buffer_used_bytes
    )


@router.get("/api/agents")
def get_agents():
    return {"agents": agent_registry.list()}
