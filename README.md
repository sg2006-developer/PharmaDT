# PharmaDT

**A digital twin of a pharmaceutical supply chain. Five autonomous agents keep it stocked, and a signed, hash-chained ledger records every custody handoff so tampering and counterfeits can be detected.**

[![CI](https://github.com/sg2006-developer/PharmaDT/actions/workflows/ci.yml/badge.svg)](https://github.com/sg2006-developer/PharmaDT/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688)
![PostgreSQL 15](https://img.shields.io/badge/db-PostgreSQL%2015-336791)
![Docker](https://img.shields.io/badge/deploy-Docker%20Compose-2496ED)
![Tests](https://img.shields.io/badge/tests-604%20passing-brightgreen)

A three-person college project (BMSCE, Dept. of Machine Learning) by S Sanjana, Sandeep N and Sai Shreekar G.
See [docs/INTERVIEW_NOTES.md](docs/INTERVIEW_NOTES.md) for who built what.

![Ledger page: chain verification, tamper demo, Merkle proof and counterfeit check](docs/screenshots/05-ledger-verification.png)

| | |
|---|---|
| ![Simulation](docs/screenshots/03-simulation-run.png) | ![Agents](docs/screenshots/04-agents.png) |
| ![Overview](docs/screenshots/02-admin-overview.png) | ![Customer portal](docs/screenshots/07-customer-portal.png) |

---

## Contents

- [The problem](#the-problem) · [Features](#features) · [Tech stack](#tech-stack)
- [Architecture](#architecture) · [The five agents](#the-five-agents) · [The ledger](#the-provenance-ledger)
- [Getting started](#getting-started) · [Docker](#run-with-docker) · [Tests](#tests)
- [API reference](#api-reference) · [Results](#results) · [Project structure](#project-structure)
- [Deployment](#deployment) · [Limitations](#limitations) · [Future work](#future-work)
- Deep dive: [docs/ENGINEERING_NOTES.md](docs/ENGINEERING_NOTES.md) (the team's stage-by-stage write-up)

## The problem

Two problems that are usually handled separately:

1. **Medicines run out, or expire on a shelf where nobody needs them.** That is a forecasting and inventory problem.
2. **Medicines get faked or tampered with in transit.** That is a trust problem: who held this batch, and has the record been edited?

PharmaDT handles both in one simulated network: **12 nodes** (1 manufacturer, 2 warehouses, 3 distributors, 6 pharmacies) in Karnataka, **5 drugs** and **20 seeded batches**, simulated day by day for a year. The agents deal with the first problem and the ledger with the second.

## Features

- **Digital twin.** SimPy discrete-event simulation over a NetworkX graph. Demand is negative binomial (a gamma-mixed Poisson, because real demand is over-dispersed), with weekly and yearly seasonality. Stock is issued first-expired-first-out, and the cold chain can have excursions. The same seed gives a byte-identical event log.
- **Five agents** (Demand, Inventory, Expiry, Route, Anomaly). Each runs `observe → decide → act` once per simulated day, and they talk over a typed message bus. Every decision is logged with its reason, including decisions *not* to act.
- **Provenance ledger.** Each custody event is SHA-256 hash-chained to the previous one and signed with the acting node's ECDSA P-256 key. Every 64 records are anchored under an RFC 6962 Merkle root. Postgres triggers block `UPDATE`, `DELETE` and `TRUNCATE`.
- **Public verification API.** Anyone can verify the whole chain or a range, fetch a Merkle inclusion proof and re-check it offline, trace a batch from manufacturer to pharmacy, and check a pack's fingerprint for counterfeits. No login is needed for any of these.
- **Tamper demo.** It edits a mid-chain record, shows verification fail at exactly that record, then restores it. It runs from the CLI (`make tamper-demo`) and from a dashboard button.
- **Crisis scenarios.** Pandemic surge, factory shutdown, route disruption and cold-chain failure, defined in YAML (`data/scenarios/`).
- **Federated learning.** Flower plus Opacus: a federated demand model across simulated clients, with IID, non-IID and differential-privacy arms.
- **Dashboard.** One self-contained HTML page with no build step. It has an admin portal (overview, orders, simulation, agents, ledger, results, guide) and a customer portal (place and track orders).
- **Deployable.** Multi-stage Docker image, a compose stack that bootstraps itself, `/health` and `/ready` probes, and a GitHub Actions CI workflow.

## Tech stack

| Layer | Tools |
|---|---|
| Simulation | SimPy 4, NetworkX 3, NumPy, pandas |
| Agents and ML | scikit-learn (Isolation Forest), PyTorch (LSTM, autoencoder), Prophet, XGBoost, OR-Tools (CVRP routing) |
| Federated learning | Flower 1.10, Opacus 1.5 (DP accounting) |
| Ledger | `cryptography` (ECDSA P-256), SHA-256, RFC 6962 Merkle trees, PostgreSQL triggers |
| Storage | PostgreSQL 15, SQLAlchemy 2, Alembic |
| API and UI | FastAPI, OAuth2 password flow with HMAC-signed tokens, WebSocket event stream, vanilla HTML/JS dashboard |
| Ops | Docker (multi-stage), Docker Compose, GitHub Actions, ruff, pytest |

## Architecture

```mermaid
flowchart LR
    subgraph Twin["Digital twin (pharmadt/twin)"]
        SIM["SimPy world<br/>12 nodes · 5 drugs<br/>NB demand · FEFO · cold chain"]
    end

    subgraph Agents["Agent layer (pharmadt/agents)"]
        direction TB
        DA[Demand]
        IA[Inventory]
        EA[Expiry]
        RA[Route]
        AA[Anomaly]
    end

    subgraph Trust["Trust layer (pharmadt/ledger)"]
        LED["Hash-chained ledger<br/>SHA-256 · ECDSA P-256<br/>Merkle roots every 64"]
    end

    subgraph Store["PostgreSQL 15"]
        DB[("nodes · drugs · batches<br/>provenance_records<br/>agent_decisions")]
    end

    subgraph API["FastAPI (pharmadt/api)"]
        REST["REST + WebSocket"]
        UI["Dashboard (/)"]
    end

    FL["Federated learning<br/>Flower + Opacus"]

    SIM -- "world state each day" --> Agents
    Agents -- "orders, transfers, routes" --> SIM
    SIM -- "custody events" --> LED
    LED -- "append-only rows" --> DB
    Agents -- "decision log" --> DB
    LED -- "fingerprint checks" --> AA
    FL -. "trained demand model (optional)" .-> DA
    REST --> SIM
    REST --> LED
    UI --> REST
```

Every major component sits behind an abstract interface in `pharmadt/core/interfaces.py` (`ProvenanceLedger`, `Agent`, `DemandModel`). For example, the hash-chained ledger could be swapped for Hyperledger Fabric without the agents changing.

### One simulated day

```mermaid
sequenceDiagram
    autonumber
    participant T as Twin (SimPy)
    participant O as AgentOrchestrator
    participant D as Demand
    participant I as Inventory
    participant E as Expiry
    participant R as Route
    participant A as Anomaly
    participant L as Ledger

    T->>O: run_agents(world_state, day)
    O->>D: observe / decide / act
    D-->>I: forecast.data, shortage.alert
    D-->>E: demand.hotspot
    O->>I: observe / decide / act
    I-->>R: replenishment.order
    O->>E: observe / decide / act
    E-->>R: redistribution.request (Vickrey auction winner)
    O->>R: observe / decide / act
    R-->>T: route.plan (advisory)
    O->>A: observe / decide / act
    A->>L: verify batch fingerprint
    A-->>E: counterfeit.flag
    T->>L: anchor custody events (dispatched / received / dispensed)
```

Agents run in **dependency order** (Demand → Inventory → Expiry → Route → Anomaly), not registration order, because each one reads what the previous one published.

## The five agents

```mermaid
flowchart LR
    D[Demand Agent] -- forecast.data --> I[Inventory Agent]
    D -- shortage.alert --> I
    D -- demand.hotspot --> E[Expiry Agent]
    A[Anomaly Agent] -- counterfeit.flag --> E
    I -- replenishment.order --> R[Route Agent]
    E -- redistribution.request --> R
    R -- route.plan --> T[(Digital twin)]
    L[(Ledger)] -- ledger.event --> A
```

The bus topics are an `enum`, not free strings. A mistyped topic would otherwise reach nobody and raise nothing. A test checks that the enum still matches these eight edges.

| Agent | What it decides | How |
|---|---|---|
| **Demand** | 14-day demand forecast per (pharmacy, drug); shortage and hotspot alerts | A moving average in the simulation (MASE 0.60 on the shared test set). An LSTM or Prophet model can be plugged in through `DemandModel`. It forecasts **only consumer-facing nodes**, because forecasting upstream order bursts caused a bullwhip effect (+68% inventory). |
| **Inventory** | When and how much each node reorders | Reorder point = expected demand over the **echelon** lead time + `z·σ·√L` safety stock. `z = 0.84` was measured to beat the textbook 1.65 on every metric over 5 seeds. The first version, which used only the last hop's lead time, was 363% *worse* than the naive baseline. |
| **Expiry** | Moves near-expiry stock to nodes that will sell it in time | A **second-price (Vickrey) auction** over surplus stock, where a bid is the sellable units times unit value minus transport cost, and the reserve is the disposal cost. Second-price makes truthful bidding the dominant strategy. The look-ahead horizon is 120 days. |
| **Route** | Delivery routes for the day's shipments | OR-Tools CVRP. Its plan is **advisory**: shipment timing comes from network transit times. On the CVRPLIB benchmark it is 2.25% from published optima (3 of 4 instances solved in 30 s). |
| **Anomaly** | Flags suspicious shipments and counterfeits | An Isolation Forest and an autoencoder over 12 shipment features, plus the ledger's fingerprint check. The ML models caught **0 of 15** counterfeits, because a fake batch moves normally. Only the ledger catches those. |

Design rule: subclasses **cannot override `act()`**. `BaseAgent.__init_subclass__` raises if they try, because `act()` writes the audit log. Agents customise `apply()` instead.

## The provenance ledger

### What a record is

```mermaid
flowchart LR
    G["GENESIS<br/>prev = 000…0"] --> R1
    subgraph R1["record n"]
      direction TB
      F1["fields: batch_id, event_type,<br/>from/to node, payload, sim_day, signer"]
      H1["record_hash = SHA256(canonical(fields) ‖ prev_hash)"]
      S1["signature = ECDSA_P256(signer_key, record_hash)"]
    end
    R1 -- "prev_hash" --> R2
    subgraph R2["record n+1"]
      direction TB
      F2["fields …"]
      H2["record_hash = SHA256(… ‖ hash(n))"]
      S2["signature …"]
    end
    R2 --> MORE["…"]
    MORE --> M["every 64th record also stores<br/>the block's Merkle root (RFC 6962)"]
```

- **Hash chain (tamper evidence).** Each hash covers the record's content *and* its predecessor's hash. Editing one record changes its hash, which breaks the link from every record after it.
- **Signatures (non-repudiation and write permission).** Each node has its own P-256 keypair. Public keys are stored in the `nodes` table (the registry), and a node without a registered key cannot write.
- **Merkle roots (cheap proofs).** You can prove that one record is in a 64-record block with about 6 sibling hashes instead of all 64. The tree follows RFC 6962 (Certificate Transparency), not Bitcoin's design, because Bitcoin's rule of duplicating the last odd leaf allows root collisions (CVE-2012-2459).
- **Triggers (prevention).** `no_update`, `no_delete` and `no_truncate` reject mutation inside Postgres, so the protection holds even against buggy application code. `TRUNCATE` needs its own statement-level trigger because row-level `DELETE` triggers do not fire for it.
- **Batch fingerprint (anti-counterfeit).** A batch's fingerprint is SHA-256 over its identity (id, drug, manufacturer, dates, quantity), registered at manufacture. A pack presenting a different fingerprint, or an unknown batch id, is a suspected counterfeit.

**Why not a blockchain?** One consortium runs every node, so there are no mutually distrusting validators. Distributed consensus would add cost without protecting against anything in this threat model. Tamper *evidence* is what matters, and a signed hash chain provides it.

### How verification catches tampering

```mermaid
sequenceDiagram
    autonumber
    actor Attacker as Insider with DB access
    participant PG as Postgres
    participant V as verify_chain()
    actor Auditor

    Attacker->>PG: UPDATE provenance_records SET payload=…
    PG-->>Attacker: ERROR: append-only (trigger)
    Attacker->>PG: ALTER TABLE … DISABLE TRIGGER no_update
    Attacker->>PG: UPDATE … quantity = 999999 (seq 6808)
    Auditor->>V: GET /ledger/verify
    loop every record in seq order
        V->>V: prev_hash == previous record_hash?
        V->>V: SHA256(fields ‖ prev_hash) == record_hash?
        V->>V: ECDSA verify(signer public key)?
    end
    V-->>Auditor: valid=false, broken_at_seq=6808,<br/>"record_hash does not match its contents; the record was edited"
```

The two controls are independent. The triggers *prevent* edits, and the hash chain *detects* them. An attacker who disables the triggers still cannot get past verification without re-signing every later record with every node's private key.

**Fixed in this pass (good to talk about):** a full verification used to check the genesis link only when the first record had `seq == 1`. Postgres sequences have gaps (every rolled-back insert uses up a value), so on a real database the chain started at seq 1734, and **deleting the head of the ledger still verified as VALID**. A full walk now always requires the genesis link, and a ranged walk links to the record before the range. Regression tests cover both cases.

Try it:

```bash
make tamper-demo                                   # CLI walk-through
curl localhost:8000/ledger/verify                  # whole chain
curl "localhost:8000/ledger/verify?start=100&end=500"
curl localhost:8000/ledger/proof/64                # Merkle inclusion proof
curl -X POST localhost:8000/ledger/fingerprint \
     -H 'content-type: application/json' \
     -d '{"batch_id":"BATCH-0001","fingerprint":"<64 hex chars>"}'
```

## Getting started

### Prerequisites

- Python **3.12** (3.11 also works; 3.13 does not, because Prophet and PyTorch 2.4 have no wheels for it)
- Docker, for Postgres or the whole stack
- `make` (optional; every target is a single command you can copy out of the `Makefile`)

### Local setup

```bash
git clone https://github.com/sg2006-developer/PharmaDT.git && cd PharmaDT
python3.12 -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
make install            # dev + runtime pins, torch from the CPU index (~200 MB, not 2.5 GB)
cp .env.example .env

make db-up              # Postgres 15 in Docker, waits until healthy
make migrate            # Alembic: schema + ledger triggers
make seed               # 12 nodes, 5 drugs, 20 batches
make keys               # one ECDSA keypair per node (private keys in data/keys/, gitignored)

make sim-anchor         # simulate 365 days, anchor ~13.6k custody events
make verify-chain       # walk every hash and signature
make tamper-demo        # show tampering being caught, then restore
make api                # dashboard on http://localhost:8000, docs on /docs
```

Sign in to the dashboard with the demo accounts `admin` / `pharmadt` (Admin tab) or `customer` / `pharmadt` (Customer tab). These are hard-coded demo users, so replace them before any real deployment.

Other useful targets: `make doctor` (checks the machine and prints a fix for each failure), `make gate` (whole-system integration gate), `make evaluate` (10-seed experiment matrix), `make crisis`, `make federated`, `make help`.

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg2://pharmadt:pharmadt@localhost:5432/pharmadt` | SQLAlchemy URL |
| `API_SECRET_KEY` | `dev-only-not-a-production-secret` | Signs bearer tokens. **Set this in any shared deployment.** |
| `SIM_SEED` | `42` | Seeds every random process; same seed, identical event log |
| `SIM_DAYS` | `365` | Default simulation length |
| `NUM_NODES` | `12` | Network size |
| `CALIBRATE_DRUG_MIX` | `false` | Use the real CMS Part D spread (about 10× between drugs) instead of about 2× |
| `KAGGLE_API_TOKEN` | unset | Only needed for `make data` (dataset download) |
| `DB_PORT` / `API_PORT` | `5432` / `8000` | Compose host ports |
| `BOOTSTRAP_LEDGER` | `true` | Compose: anchor a simulated year if the ledger is empty on start |

Every tunable constant lives in `pharmadt/config.py` (pydantic-settings), so any field there can be overridden by an env var of the same name.

## Run with Docker

```bash
cp .env.example .env          # optional: set API_SECRET_KEY, ports
docker compose up -d --build --wait
make smoke                    # /health, /ready, /ledger/verify
open http://localhost:8000
```

```mermaid
flowchart LR
    U[Browser / curl] -->|":8000"| API
    subgraph compose["docker compose"]
        API["api (pharmadt-api)<br/>entrypoint: migrate → seed → keys →<br/>anchor if empty → uvicorn"]
        DB[("db<br/>postgres:15-alpine")]
        V1[("volume: pgdata")]
        V2[("volume: keys")]
        API -->|"healthy db"| DB
        DB --- V1
        API --- V2
    end
```

- **Multi-stage image.** The builder resolves the wheels into a venv, and the runtime image copies only that venv and the source. It runs as a non-root user, has a `HEALTHCHECK` on `/health`, and uses CPU-only torch.
- **Idempotent entrypoint.** Restarting the container never re-seeds or re-anchors.
- **Signing keys on a named volume.** The public halves live in Postgres, so a rebuilt container must keep the same private keys. The keyring refuses a key file that does not match its registered public key, rather than writing records that could never verify.

## Tests

```bash
make test-fast     # 590 tests, ~15 s (needs the database from "Local setup")
make test          # 604 tests including full-length runs, ~20 s
make cov           # with a coverage report
make lint          # ruff
```

Every database test runs inside a transaction that is rolled back, so the suite can share the database the simulation uses without leaving rows behind. Ledger API tests inject a rolled-back ledger through FastAPI's dependency override, so they exercise real Postgres triggers and real signatures over HTTP. The 15 skipped tests need the external datasets (`make data`).

CI (`ci/github-actions-ci.yml`; move it to `.github/workflows/ci.yml` to enable it, see the note at the top of the file) runs three jobs: ruff; pytest against a Postgres service container followed by an end-to-end anchor → verify → tamper-demo; and a `docker compose up --wait` smoke test.

## API reference

Interactive docs are at `/docs`. Reads are open; anything that changes the world needs an admin token. The idea is that an auditor should be able to verify the chain without credentials.

| Method and route | Auth | Purpose |
|---|---|---|
| `POST /auth/token` | — | OAuth2 password flow; returns a bearer token |
| `GET /health` · `GET /ready` | — | Liveness (no DB) and readiness (DB plus schema) |
| `POST /simulation/run?days=&seed=&scenario=` | admin | Start a run in the background |
| `GET /simulation/state` · `GET /kpi` | — | Progress, per-node stock health, KPIs |
| `GET /agents/decisions` · `GET /agents/summary` | — | Decision log with reasons; per-agent activity |
| `GET /ledger/verify?start=&end=` | — | Verify the whole chain or a seq range; returns `broken_at_seq` and the reason |
| `GET /ledger/proof/{seq}` | — | Merkle audit path, root, and server-side check |
| `GET /ledger/provenance/{batch_id}` | — | Custody trail, manufacturer to pharmacy |
| `GET /ledger/batch/{batch_id}` | — | Registered batch and its public fingerprint |
| `POST /ledger/fingerprint` | — | Counterfeit check: `{batch_id, fingerprint}` → `authentic` |
| `POST /ledger/tamper-demo?seq=` | admin | Edit → verify → restore, returns all three states |
| `GET /crisis/scenarios` · `POST /crisis/inject` | — / admin | What-if scenarios |
| `GET/POST /orders…` · `GET /catalog` | customer/admin | Customer order book and tracking |
| `GET /results` · `GET /results/{key}` | — | Experiment results read from `experiments/` |
| `WS /ws/events` | — | Live event stream |

## Results

All numbers are read from the committed files in `experiments/`. Re-run them with the command shown.

| Result | Value | Source / command |
|---|---|---|
| Stockout rate, no agents → all agents | 0.257% → 0.036% (**−86%**) | `ablation_matrix.json`, 10 seeds · `make evaluate` |
| Wastage, agents without → with Expiry Agent | 670 → 72 units (**−89%**) | same file |
| Unmet demand across four crises | 121,851 → 46,415 units (**−62%**) | `crisis.json` · `make crisis` |
| Anomaly recall, best ML model → ML + ledger | 0.619 → 0.976 (precision 0.36) | `anomaly_detection.json` · `make anomaly-eval` |
| Routing gap to CVRPLIB optima | 2.25% mean (3 of 4 instances solved) | `cvrplib_gap.json` · `make routing-benchmark` |
| Federated vs centralised forecast | sMAPE 16.9 (IID) vs 15.5 | `federated.json` · `make federated` |
| Full-chain verification | 13,614 records in ~1.3 s | `make verify-chain` (measured on this pass) |

Read these carefully:

- The **wastage control matters**. Compared with the *no-agent* baseline, wastage looks better without agents (119 units), but that baseline stocks out about 7× more often. It wastes less because it runs out. The fair comparison is the same agents with and without the Expiry Agent.
- The **Inventory Agent raises wastage** (119 → 670) before the Expiry Agent brings it down. The two agents are coupled.
- **Spread is large** (wastage ±902 units across seeds), which is why there are 10 seeds.
- **Forecasting:** on the shared 420-point protocol a plain moving average (sMAPE 16.2) beats the LSTM (18.1). The LSTM wins only on the broader 2,100-point sweep (13.19). This is why the in-simulation agent uses the moving average.
- **Anomaly precision is low** (0.36). High recall comes with many false alarms.

## Project structure

```text
PharmaDT/
├── pharmadt/
│   ├── twin/          # SimPy world: network, nodes, processes, state
│   ├── agents/        # base class + bus, five agents, OR-Tools routing
│   ├── ledger/        # hash chain, ECDSA keyring, RFC 6962 Merkle, verify + tamper demo
│   ├── ml/            # forecasting (MA/LSTM/Prophet), anomaly models, preprocessing
│   ├── federated/     # Flower client/server, partitioning, DP accounting
│   ├── crisis/        # scenario loader, injector, experiment
│   ├── api/           # FastAPI app, auth, order book, static dashboard
│   ├── core/          # SQLAlchemy models, events, interfaces, seed
│   ├── gate.py        # whole-system integration gate
│   ├── evaluation.py  # 10-seed experiment matrix
│   └── config.py      # every tunable, from env
├── alembic/           # migrations (schema, ledger triggers)
├── data/scenarios/    # crisis YAMLs
├── experiments/       # committed result files the README cites
├── tests/             # 600+ pytest tests
├── docker/entrypoint.sh
├── ci/github-actions-ci.yml   # CI workflow (move to .github/workflows/ to enable)
├── scripts/screenshots.py
├── docs/              # INTERVIEW_NOTES, ENGINEERING_NOTES, viva script, screenshots
├── Dockerfile · docker-compose.yml · Makefile
└── requirements.txt · requirements-dev.txt
```

## Deployment

The image is self-contained and only needs a Postgres URL.

- **Render or Railway:** create a managed Postgres, deploy this repo as a Docker web service, and set `DATABASE_URL` and `API_SECRET_KEY`. The health check path is `/health`. Mount a persistent disk at `/app/data/keys`, or the signing keys are lost on redeploy.
- **Fly.io:** `fly launch` (it detects the Dockerfile), `fly postgres create && fly postgres attach`, and a volume at `/app/data/keys`.
- **EC2 / any VM:** `docker compose up -d --build`, behind a reverse proxy with TLS.

For anything beyond a demo, move the private keys into a KMS or HSM, replace the demo users, and set a real `API_SECRET_KEY`.

## Limitations

- **Simulated data.** Demand shape is fitted from the Rossmann retail-sales data and validated against CMS Part D. It is not real pharmacy transactions.
- **Tail truncation.** A hash chain alone cannot detect deleting the *newest* records. That needs the tip (`/ledger/verify` returns it) published somewhere the operator cannot rewrite, which this project does not do.
- **Keys on disk.** Private keys are unencrypted PEM files. That is fine for a simulation, but a real system would keep them in a KMS or HSM.
- **One operator.** The ledger runs in a single Postgres instance. It is tamper-*evident*, not Byzantine fault tolerant.
- **Advisory routing.** The Route Agent's plan does not change shipment timing.
- **Demo accounts are hard-coded** in `pharmadt/api/security.py`.
- **Demo order dates follow the wall clock** while seeded batches are dated from `SIM_START_DATE` (2026-01-01). Late in the year, the shortest-lived drug therefore has no in-date seeded batch to show on dispatched demo orders.
- **MADDPG (multi-agent RL) was cut** on purpose, as the project plan allowed for its riskiest stage.

## Future work

- Publish the chain tip and Merkle roots externally (a transparency log or a public timestamp) to close the tail-truncation gap.
- KMS-backed signing and key rotation that keeps old records verifiable.
- Feed the Route Agent's plan back into shipment timing.
- Better anomaly precision, for example by calibrating thresholds per drug and route.
- Learned multi-agent policies (the cut MADDPG stage) compared against the current heuristics.
