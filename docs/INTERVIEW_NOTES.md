# PharmaDT: interview notes

## Who built what (say this plainly)

PharmaDT is a **three-person college project** (BMSCE, Dept. of Machine Learning): S Sanjana, Sandeep N and Sai Shreekar G, guided by Dr. Monika Puttaramaiah.

What the git history shows (`Sandy-383/PharmaDT`, July to October 2026):

| Part | Built by |
|---|---|
| Digital twin, the five agents, the ledger (hash chain, ECDSA keyring, Merkle anchoring, DB triggers, tamper demo), federated learning, crisis scenarios, experiment harnesses, integration gate, the original API and dashboard | **The team.** 26 of the 28 commits are authored by Sandeep N (`Sandy-383`). |
| Admin and customer portals, order book and tracking, demo order scenarios, Agents tab, dashboard changes | **S Sanjana** (2 commits) |
| Design, experiments, report and viva work done outside git | The team. The commit history does not show individual shares, so **only claim the parts you personally did.** |
| Portfolio enhancement pass on the fork `sg2006-developer/PharmaDT`, branch `enhance/portfolio` (see "What the enhancement pass changed" below) | Sai Shreekar G, working with an AI coding assistant |

If asked "what was your part?", answer from your own memory of the project. When describing the system, say "we" for the original work, and "I" only for things you did yourself, which includes this enhancement pass.

## 30-second pitch

> "PharmaDT is a digital twin of a drug supply chain: twelve nodes from a manufacturer down to six pharmacies, simulated day by day with SimPy. Five agents run it: demand forecasting, inventory, expiry redistribution through a Vickrey auction, OR-Tools routing, and anomaly detection. Over ten seeds they cut stockouts by 86%, and the expiry agent cuts wastage by 89% against a fair control. Every custody handoff is written to a ledger where each record is SHA-256 chained to the last one and ECDSA-signed by the node that handled it, with Merkle roots for cheap proofs. If someone edits a record directly in the database, verification fails at exactly that record. It also catches counterfeits, which the ML models can't see at all, because a fake batch moves like a real one."

## Architecture walkthrough (2 minutes)

1. **Twin** (`pharmadt/twin`). SimPy processes over a NetworkX graph. Demand is negative binomial (gamma-mixed Poisson, because real demand is over-dispersed) with weekly and yearly seasonality. Stock is issued first-expired-first-out, and cold-chain excursions are modelled. The twin is deterministic: the same seed gives a byte-identical event log, and therefore the same ledger tip hash. I saw this directly: the chain tip from a local run and from a fresh Docker container was identical, `9683453c…`.
2. **Agents** (`pharmadt/agents`). `BaseAgent` defines `observe → decide → act`, and `act()` cannot be overridden because it writes the audit log. The orchestrator runs the agents in dependency order once per simulated day. They communicate over a typed message bus whose eight topics are the edges of the architecture diagram.
3. **Ledger** (`pharmadt/ledger`). `record_hash = SHA256(canonical_json(fields) ‖ prev_hash)` and `signature = ECDSA_P256(node_key, record_hash)`. Every 64th record stores an RFC 6962 Merkle root. Postgres triggers block UPDATE, DELETE and TRUNCATE.
4. **API** (`pharmadt/api`). FastAPI. Read endpoints are open (verify, proof, provenance, fingerprint), and anything that changes state needs an admin bearer token. There is a WebSocket event stream, and the dashboard is a single HTML page served at `/`.
5. **Storage.** PostgreSQL 15 with Alembic migrations. Invariants are enforced with CHECK constraints and triggers, because bulk inserts skip Python validation.

## Key design decisions and trade-offs

| Decision | Why | Trade-off |
|---|---|---|
| Hash-chained ledger rather than a blockchain | One consortium runs all the nodes, so there are no mutually distrusting validators and consensus adds cost without adding protection | Not Byzantine fault tolerant; you trust one database operator for availability, but not for integrity |
| Triggers *and* a hash chain | Triggers prevent edits and the chain detects them. An attacker who disables the triggers is still caught | Two mechanisms to maintain |
| RFC 6962 Merkle trees, not Bitcoin-style | Bitcoin duplicates the last odd leaf, which allows root collisions (CVE-2012-2459) | Slightly more complex split rule |
| `recorded_at` timestamp left out of the hash | A database `TIMESTAMPTZ` might not render back to the exact string that was hashed, which would raise false tamper alarms | The time is protected by the triggers, not the hash |
| Safety stock `z = 0.84`, not 1.65 | Measured over 5 seeds it was better on stockouts, wastage and inventory at once, because echelon lead time already provides most of the buffer | Not the textbook answer, so you have to defend it with data |
| Demand forecast only at consumer-facing nodes | Upstream "demand" is the system's own order bursts. Forecasting it caused a bullwhip effect (+68% inventory) | Upstream nodes rely on the inventory policy alone |
| Vickrey (second-price) auction for redistribution | Truthful bidding is the dominant strategy, so stock goes to whoever can actually sell it in time | Ignores multi-unit bundle effects |
| Moving average in the simulation instead of the LSTM | On the shared 420-point test, the moving average scored sMAPE 16.2 and the LSTM 18.1 | The LSTM only wins on the broader sweep |
| Single HTML dashboard, not React | No build step or CDN, so it works on any demo machine | Less componentised |

## Likely interview questions

**Q: Why not just use a blockchain?**
Blockchain consensus solves the problem of agreeing on history among parties who don't trust each other. Here one consortium runs every node, so what we need is tamper *evidence*: proof that nobody edited history. A signed hash chain provides that at a tiny fraction of the cost. The `ProvenanceLedger` interface means Hyperledger Fabric could be dropped in later.

**Q: How exactly is tampering detected?**
Verification walks the records in seq order and checks three things for each one: its `prev_hash` equals the previous record's hash; recomputing SHA-256 over its fields and `prev_hash` gives its stored `record_hash`; and its ECDSA signature verifies against the signer's registered public key. An edit breaks the second check and names the exact seq. Re-hashing to hide the edit breaks the link to the next record. Re-hashing everything after it would require every affected node's private key to re-sign.

**Q: Can anything get past it?**
Yes. Deleting the *newest* records: a hash chain on its own can't tell a shorter chain from a truncated one. The fix is to publish the tip hash or the Merkle roots somewhere the operator can't rewrite. `/ledger/verify` returns the tip so an auditor can keep it. A stolen private key also lets an attacker forge records for that node, which is why production keys belong in a KMS or HSM.

**Q: Tell me about a bug you found.** (From this enhancement pass.)
A full verification only checked the genesis link when the first record had `seq == 1`. Postgres sequences have gaps, because a rolled-back insert still uses up a value. On my database the chain started at seq 1734, so deleting the first records still verified as VALID. I fixed it so a full walk always requires the genesis link and a ranged walk links to the record before the range, and I added regression tests. A second bug: running two databases against one `data/keys/` directory overwrote one database's private keys, and new records then silently failed verification. The keyring now checks a loaded key against its registered public key and refuses a mismatch.

**Q: How does the Merkle proof work?**
Leaves are `SHA256(0x00 ‖ record_hash)` and internal nodes are `SHA256(0x01 ‖ left ‖ right)`. The tree splits at the largest power of two, per RFC 6962. To prove that one record is in a 64-record block, you send about 6 sibling hashes, each tagged left or right. The client folds them up and compares the result with the stored root. `GET /ledger/proof/{seq}` returns exactly that, and a test re-runs the check from the JSON alone.

**Q: Why did ML catch 0 of 15 counterfeits?**
A counterfeit batch moves through the network normally: normal quantity, normal transit time, normal route. Nothing in the shipment features looks unusual. What *is* wrong is its identity, and only the ledger's fingerprint check can see that. Adding the ledger raised recall from 0.619 to 0.976. Precision is still low (0.36).

**Q: Why is wastage measured against "agents minus Expiry" instead of "no agents"?**
The no-agent baseline wastes less only because it runs out of stock about 7× more often. Comparing wastage between policies with different service levels mostly measures the service level. The fair control changes one thing, the Expiry Agent.

**Q: How do you test something append-only?**
Each test runs inside a transaction that is rolled back. Tests that need an empty ledger disable the triggers *inside* that transaction, so the rollback restores everything. The HTTP tests inject a ledger bound to that transaction through FastAPI's dependency override, so they exercise the real triggers and real signatures without permanently writing anything.

**Q: What would you do differently?**
Externally anchor the tip (see above); keep keys in a KMS; make the route plan actually affect shipment timing; and calibrate anomaly thresholds per route to improve precision.

## Metrics (measured, from `experiments/` or this pass)

| Metric | Value |
|---|---|
| Stockout rate, no agents → all agents (10 seeds) | 0.257% → 0.036% (−86%) |
| Wastage, without → with Expiry Agent | 670 → 72 units (−89%), with large spread (±902) |
| Unmet demand, four crisis scenarios | 121,851 → 46,415 (−62%) |
| Anomaly recall / precision, ML + ledger | 0.976 / 0.36 |
| CVRP gap to published optima | 2.25% (3 of 4 instances solved in 30 s) |
| Ledger size for one simulated year | 13,614 custody records; full verification ~1.3 s |
| Tests | 604 passing (590 fast + 14 full-length), 15 skipped because they need external datasets |
| Docker image | ~1.05 GB content (CPU torch, Prophet, OR-Tools, Flower) |

Be careful: `docs/viva-script.md` and older parts of the engineering notes quote −88.7% stockouts and a −35.9% wastage figure from an older run (`experiments/matrix_run.log`). Use the numbers above.

## What the enhancement pass changed

- **Runs cleanly.** Fixed two tests that depended on database state or the wall clock (one began failing in December 2026). Keys are issued automatically in the test session. Runtime and dev requirements are split, and torch installs from the CPU index.
- **Ledger verification.** Closed the head-truncation hole. Added `KeyMismatch` protection. The tamper demo now selects records that actually exist when seq has gaps.
- **API.** `/ledger/verify` accepts a range, and there are new endpoints `/ledger/proof/{seq}`, `/ledger/fingerprint`, `/ledger/batch/{id}` and `/ready`.
- **Dashboard.** New Merkle-proof and counterfeit-check cards on the Ledger page.
- **Tests.** 13 HTTP-level ledger tests (including end-to-end tamper detection over HTTP), plus regression tests for both bugs.
- **Ops.** Multi-stage non-root Docker image with a health check; a compose stack that migrates, seeds, issues keys and anchors on first start; a keys volume; a CI workflow (lint, tests plus an end-to-end ledger run, and a compose smoke test) in `ci/github-actions-ci.yml`, to be moved into `.github/workflows/`.
- **Docs.** New README with Mermaid diagrams, these notes, and screenshots generated by `scripts/screenshots.py`.

## What I would improve next

1. An external transparency log for the chain tip and Merkle roots.
2. Key rotation that keeps old signatures verifiable (key epochs in the registry).
3. Let the Route Agent's plan drive shipment timing, then measure delivery cost honestly.
4. Better anomaly precision, for example with per-route thresholds or a supervised model trained on the injected anomalies.
5. A real React or HTMX front end if the dashboard keeps growing.
