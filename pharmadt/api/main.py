"""FastAPI backend — Layer 6 of the HLD.

Routes are exactly those the guide specifies, plus the token endpoint OAuth2
needs. The dashboard is served from ``/`` so ``docker compose up`` gives a
working system rather than an API that something else has to be pointed at.

Read endpoints are open; anything that **starts a run or injects a crisis
requires an admin token**. That split is deliberate: an auditor should be able to
verify the chain without credentials — the whole point of a public verification
surface — while nobody unauthenticated should be able to perturb the world
under someone else's demo.

Two portals share this API. The **admin portal** is the control room: the
simulation, the ledger, the experiment results, and every customer order. The
**customer portal** places and tracks that customer's own orders and nothing
else; a customer token is refused (403) on every admin action.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import HTMLResponse
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, Field

from pharmadt.api import orders as order_book
from pharmadt.api.security import (
    authenticate,
    create_token,
    profile,
    require_admin,
    require_customer,
    require_user,
)
from pharmadt.api.session import session

DASHBOARD = Path(__file__).parent / "static" / "dashboard.html"

app = FastAPI(
    title="PharmaDT",
    version="2.0",
    description=(
        "Digital twin, cryptographic provenance ledger, and five autonomous "
        "agents for a pharmaceutical supply chain."
    ),
)


# ── Auth ──────────────────────────────────────────────────────────────


@app.post("/auth/token", tags=["auth"])
async def issue_token(form: OAuth2PasswordRequestForm = Depends()) -> dict[str, str]:
    """OAuth2 password flow (NFR-04).

    Demo accounts, all with password ``pharmadt``: ``admin`` (admin portal) and
    ``customer`` or ``hospital`` (customer portal).
    """
    user = authenticate(form.username, form.password)
    if user is None:
        # One message for both cases: distinguishing them tells an attacker
        # which usernames exist.
        raise HTTPException(status_code=401, detail="Incorrect username or password.")
    return {
        "access_token": create_token(user["username"], user["role"]),
        "token_type": "bearer",
        "role": user["role"],
        "name": user["name"],
        "default_node": user["default_node"],
    }


@app.get("/auth/me", tags=["auth"])
async def who_am_i(user: dict[str, Any] = Depends(require_user)) -> dict[str, str]:
    """The signed-in account, so a reloaded page can restore the right portal."""
    return profile(user["sub"])


# ── Simulation ────────────────────────────────────────────────────────


@app.post("/simulation/run", tags=["simulation"])
async def run_simulation_endpoint(
    days: int = Query(365, ge=1, le=3650),
    seed: int = Query(42),
    with_agents: bool = Query(True),
    scenario: str | None = Query(None),
    user: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Start a run. Returns immediately; poll /simulation/state for progress."""
    if not session.start(days, seed, with_agents, scenario):
        raise HTTPException(
            status_code=409,
            detail="A simulation is already running. Wait for it to finish.",
        )
    return {"started": True, **session.state.as_dict()}


@app.get("/simulation/state", tags=["simulation"])
async def simulation_state() -> dict[str, Any]:
    """Run status, current day, and per-node stock health for the map."""
    world = session.world
    return {
        **session.state.as_dict(),
        "current_day": int(world.env.now) if world is not None else 0,
        "event_count": len(world.events) if world is not None else 0,
        "nodes": session.node_health(),
    }


@app.get("/kpi", tags=["simulation"])
async def kpis() -> dict[str, Any]:
    """Headline KPIs for the current run."""
    if session.world is None:
        raise HTTPException(status_code=404, detail="No simulation has been run yet.")
    return session.kpis()


# ── Agents ────────────────────────────────────────────────────────────


@app.get("/agents/decisions", tags=["agents"])
async def agent_decisions(
    limit: int = Query(100, ge=1, le=1000),
    agent: str | None = Query(None),
) -> dict[str, Any]:
    """Recent agent decisions with their justifications (NFR-08)."""
    rows = session.decisions(limit, agent)
    return {"count": len(rows), "decisions": rows}


@app.get("/agents/summary", tags=["agents"])
async def agents_summary() -> dict[str, Any]:
    """Per-agent activity over the current run: counts, metrics, latest decisions."""
    return {"agents": session.agent_summary()}


# ── Ledger ────────────────────────────────────────────────────────────


def get_ledger():
    """The ledger the read endpoints use. A dependency so tests can inject one
    bound to a rolled-back transaction instead of the real, append-only table."""
    from pharmadt.ledger.chain import HashChainLedger

    return HashChainLedger()


@app.get("/ledger/verify", tags=["ledger"])
async def verify_chain(
    start: int | None = Query(None, ge=1, description="first seq to check"),
    end: int | None = Query(None, ge=1, description="last seq to check"),
    ledger=Depends(get_ledger),
) -> dict[str, Any]:
    """Walk every hash and signature. This drives the dashboard's badge.

    ``start``/``end`` scope the walk to a seq range, so an auditor can re-check
    only what was appended since their last visit.
    """
    if start is not None and end is not None and start > end:
        raise HTTPException(status_code=422, detail="start must be <= end")
    result = await asyncio.to_thread(ledger.verify_chain_detailed, start, end)
    return {
        "valid": result.valid,
        "records_checked": result.records_checked,
        "broken_at_seq": result.broken_at_seq,
        "reason": result.reason,
        "height": ledger.height(),
        "tip": ledger.tip(),
    }


@app.get("/ledger/provenance/{batch_id}", tags=["ledger"])
async def provenance(batch_id: str, ledger=Depends(get_ledger)) -> dict[str, Any]:
    """A batch's full custody trail, manufacturer to patient."""
    trace = ledger.get_provenance(batch_id)
    if not trace:
        raise HTTPException(
            status_code=404, detail=f"No provenance recorded for {batch_id}."
        )
    return {"batch_id": batch_id, "records": len(trace), "trace": trace}


@app.get("/ledger/proof/{seq}", tags=["ledger"])
async def inclusion_proof(seq: int, ledger=Depends(get_ledger)) -> dict[str, Any]:
    """Merkle inclusion proof for one record.

    Returns the audit path (sibling hashes, each tagged left/right) and the
    block root stored on the ledger, and re-checks the proof server-side. A
    client holding only the root can repeat the check with
    ``pharmadt.ledger.merkle.verify_inclusion`` in O(log n) hashes.
    """
    from pharmadt.ledger import merkle
    from pharmadt.ledger.chain import LedgerError

    try:
        proof, root = ledger.inclusion_proof(seq)
    except LedgerError as exc:
        status = 404 if "no record" in str(exc) else 409
        raise HTTPException(status_code=status, detail=str(exc)) from None
    record_hash = ledger.get_record(seq)["record_hash"]
    return {
        "seq": seq,
        "record_hash": record_hash,
        "merkle_root": root,
        "proof": [{"hash": h, "side": side} for h, side in proof],
        "verified": merkle.verify_inclusion(record_hash, proof, root),
    }


@app.get("/ledger/batch/{batch_id}", tags=["ledger"])
async def registered_batch(batch_id: str) -> dict[str, Any]:
    """A batch as registered at manufacture, including the fingerprint that would
    be printed on its packs. Public by design: the fingerprint is not a secret,
    it is a commitment that anyone can recompute and compare."""
    from pharmadt.core.db import session_scope
    from pharmadt.core.models import Batch

    def load() -> dict[str, Any] | None:
        with session_scope() as s:
            b = s.get(Batch, batch_id)
            if b is None:
                return None
            return {
                "batch_id": b.batch_id,
                "drug_id": b.drug_id,
                "manufacturer_id": b.manufacturer_id,
                "mfg_date": b.mfg_date.isoformat(),
                "expiry_date": b.expiry_date.isoformat(),
                "quantity": b.quantity,
                "fingerprint": b.batch_fingerprint,
            }

    batch = await asyncio.to_thread(load)
    if batch is None:
        raise HTTPException(status_code=404, detail=f"No batch registered as {batch_id}.")
    return batch


class FingerprintCheck(BaseModel):
    batch_id: str = Field(..., min_length=1, max_length=64)
    fingerprint: str = Field(..., min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")


@app.post("/ledger/fingerprint", tags=["ledger"])
async def check_fingerprint(
    body: FingerprintCheck, ledger=Depends(get_ledger)
) -> dict[str, Any]:
    """Anti-counterfeit check: does the fingerprint printed on a pack match the
    one recomputed from the registered batch? An unknown batch id fails too."""
    authentic = ledger.verify_batch_fingerprint(body.batch_id, body.fingerprint)
    return {
        "batch_id": body.batch_id,
        "authentic": authentic,
        "verdict": "authentic" if authentic else "suspected counterfeit",
    }


@app.post("/ledger/tamper-demo", tags=["ledger"])
async def tamper_demo(
    seq: int | None = Query(None, description="record to edit; default is mid-chain"),
    user: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Edit a record, show the chain catching it, and restore it.

    Behind a token because it writes to the ledger, even though it puts back
    exactly what it took. Read-only verification stays open to everyone.
    """
    from pharmadt.ledger.demo import tamper_and_restore

    try:
        return await asyncio.to_thread(tamper_and_restore, seq)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


# ── Crisis ────────────────────────────────────────────────────────────


@app.get("/crisis/scenarios", tags=["crisis"])
async def list_scenarios() -> dict[str, Any]:
    """Available what-if scenarios, for the dashboard's picker."""
    from pharmadt.crisis.scenarios import load_all

    return {
        "scenarios": [
            {
                "name": s.name,
                "description": s.description,
                "trigger_day": s.trigger_day,
                "duration_days": s.duration_days,
            }
            for s in load_all()
        ]
    }


@app.post("/crisis/inject", tags=["crisis"])
async def inject_crisis(
    scenario: str = Query(..., description="scenario name, e.g. pandemic_surge"),
    days: int = Query(365, ge=1, le=3650),
    seed: int = Query(42),
    user: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Run the simulation with a disruption injected (FR-09)."""
    from pharmadt.crisis.scenarios import load_scenario

    try:
        loaded = load_scenario(scenario)
    except FileNotFoundError:
        raise HTTPException(
            status_code=404, detail=f"No scenario named {scenario!r}."
        ) from None

    if not session.start(days, seed, True, scenario):
        raise HTTPException(status_code=409, detail="A simulation is already running.")
    return {
        "started": True,
        "scenario": loaded.name,
        "trigger_day": loaded.trigger_day,
        "duration_days": loaded.duration_days,
    }


# ── Orders (customer portal, and the admin's fulfilment queue) ──────


class OrderRequest(BaseModel):
    drug_id: str
    quantity: int = Field(ge=1)
    deliver_to: str
    priority: str = "standard"
    notes: str = ""


class StatusUpdate(BaseModel):
    status: str
    note: str = ""


@app.get("/catalog", tags=["orders"])
async def order_catalog() -> dict[str, Any]:
    """Orderable drugs and delivery points. Static fixture data, so open."""
    return order_book.catalog()


@app.get("/orders/quote", tags=["orders"])
async def quote(
    deliver_to: str = Query(...),
    priority: str = Query("standard"),
) -> dict[str, Any]:
    """Supplier, route and lead time for a delivery point, before ordering."""
    try:
        return order_book.plan_route(deliver_to, priority)
    except order_book.OrderError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@app.post("/orders", tags=["orders"], status_code=201)
async def place_order(
    body: OrderRequest, user: dict[str, Any] = Depends(require_customer)
) -> dict[str, Any]:
    try:
        return order_book.place_order(
            user, body.drug_id, body.quantity, body.deliver_to, body.priority, body.notes
        )
    except order_book.OrderError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@app.get("/orders", tags=["orders"])
async def list_orders(
    status: str | None = Query(None), user: dict[str, Any] = Depends(require_user)
) -> dict[str, Any]:
    """A customer's own orders, or every order for an admin. Newest first."""
    rows = order_book.list_orders(user, status)
    return {"count": len(rows), "orders": rows}


@app.post("/orders/demo", tags=["orders"])
async def load_demo_orders(
    scenario: str = Query(..., description="smooth, disrupted, or clear"),
    user: dict[str, Any] = Depends(require_admin),
) -> dict[str, Any]:
    """Replace the order book with a demonstration scenario."""
    from pharmadt.api import demo_orders

    if scenario not in (*demo_orders.SCENARIOS, "clear"):
        raise HTTPException(status_code=404, detail=f"No demo scenario named {scenario!r}.")
    return await asyncio.to_thread(demo_orders.load, scenario)


@app.get("/orders/summary", tags=["orders"])
async def order_summary(user: dict[str, Any] = Depends(require_admin)) -> dict[str, int]:
    return order_book.summary()


@app.get("/orders/{order_id}", tags=["orders"])
async def get_order(
    order_id: str, user: dict[str, Any] = Depends(require_user)
) -> dict[str, Any]:
    order = order_book.get_order(user, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail=f"No order {order_id}.")
    return order


@app.post("/orders/{order_id}/status", tags=["orders"])
async def update_order(
    order_id: str, body: StatusUpdate, user: dict[str, Any] = Depends(require_user)
) -> dict[str, Any]:
    """Admins advance an order one step or cancel it; customers may cancel
    their own before dispatch."""
    try:
        return order_book.update_status(user, order_id, body.status, body.note)
    except LookupError:
        raise HTTPException(status_code=404, detail=f"No order {order_id}.") from None
    except order_book.OrderError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@app.post("/orders/{order_id}/resolve", tags=["orders"])
async def resolve_order_issue(
    order_id: str, user: dict[str, Any] = Depends(require_admin)
) -> dict[str, Any]:
    """Apply the recorded fix for a disrupted order: reroute, resupply or replace."""
    try:
        return order_book.resolve_issue(user, order_id)
    except LookupError:
        raise HTTPException(status_code=404, detail=f"No order {order_id}.") from None
    except order_book.OrderError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


# ── System readiness ──────────────────────────────────────────────────


@app.get("/system/doctor", tags=["ops"])
async def system_doctor() -> dict[str, Any]:
    """The readiness checks, with the fix beside each failure.

    The same checks ``make doctor`` runs. Surfaced here because the commonest
    demo failure is environmental — a stopped container, an unseeded database —
    and the browser is where someone notices the symptom.
    """
    from pharmadt.doctor import run_checks

    checks = await asyncio.to_thread(run_checks)
    rows = [
        {
            "name": c.name,
            "passed": c.passed,
            "detail": c.detail,
            "fix": c.fix,
            "optional": c.optional,
        }
        for c in checks
    ]
    failed = [r for r in rows if not r["passed"] and not r["optional"]]
    return {
        "ready": not failed,
        "passed": sum(r["passed"] for r in rows),
        "total": len(rows),
        "checks": rows,
    }


# ── Experiment results ────────────────────────────────────────────────


@app.get("/results", tags=["results"])
async def all_results() -> dict[str, Any]:
    """Every experiment's measured results, in one normalised shape."""
    from pharmadt.api.results import load_all

    return {"results": [a.as_dict() for a in await asyncio.to_thread(load_all)]}


@app.get("/results/{key}", tags=["results"])
async def one_result(key: str) -> dict[str, Any]:
    from pharmadt.api.results import load

    artifact = await asyncio.to_thread(load, key)
    if artifact is None:
        raise HTTPException(status_code=404, detail=f"No results named {key!r}.")
    return artifact.as_dict()


# ── Live events ───────────────────────────────────────────────────────


@app.websocket("/ws/events")
async def event_stream(websocket: WebSocket) -> None:
    """Stream simulation events as they are emitted.

    Sends only what is new since the last frame rather than the whole log — a
    365-day run emits ~14,000 events, and re-sending the accumulated history
    every tick would grow quadratically and stall the browser.
    """
    await websocket.accept()
    try:
        while True:
            events = session.new_events()
            if events:
                await websocket.send_json(
                    {
                        "type": "events",
                        "day": int(session.world.env.now) if session.world else 0,
                        "events": events,
                    }
                )
            else:
                await websocket.send_json(
                    {"type": "status", **session.state.as_dict()}
                )
            await asyncio.sleep(0.4)
    except WebSocketDisconnect:
        return


# ── Dashboard ─────────────────────────────────────────────────────────


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def dashboard() -> HTMLResponse:
    if not DASHBOARD.exists():
        return HTMLResponse(
            "<h1>PharmaDT API</h1><p>The dashboard is not built. "
            'API documentation is at <a href="/docs">/docs</a>.</p>'
        )
    return HTMLResponse(DASHBOARD.read_text(encoding="utf-8"))


@app.get("/health", tags=["ops"], include_in_schema=False)
async def health() -> dict[str, str]:
    """Liveness: the process is up. Deliberately does not touch the database."""
    return {"status": "ok"}


@app.get("/ready", tags=["ops"])
async def ready() -> dict[str, Any]:
    """Readiness: the database answers and the schema is migrated."""
    from sqlalchemy import text

    from pharmadt.core.db import engine

    def probe() -> int:
        with engine.connect() as conn:
            return conn.execute(text("SELECT count(*) FROM provenance_records")).scalar_one()

    try:
        height = await asyncio.to_thread(probe)
    except Exception as exc:  # any driver error means "not ready"
        raise HTTPException(
            status_code=503, detail=f"database unavailable: {type(exc).__name__}"
        ) from None
    return {"status": "ready", "ledger_height": height}
