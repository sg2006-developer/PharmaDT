"""The ledger's public verification surface, end to end through HTTP.

Each test injects a ledger bound to the rolled-back test transaction (see
``conftest.ledger``), so the API is exercised against real Postgres, real
signatures and real triggers without ever writing to the append-only table.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from pharmadt.api.main import app, get_ledger
from pharmadt.config import settings
from pharmadt.core.events import Event, EventType
from pharmadt.core.models import Batch, ProvenanceRecord, compute_batch_fingerprint
from pharmadt.ledger import merkle


def _custody(day: int, batch_id: str = "BATCH-0001") -> Event:
    return Event(
        event_type=EventType.SHIPMENT_DISPATCHED,
        sim_day=day,
        batch_id=batch_id,
        from_node="NODE-WH-01",
        to_node="NODE-PH-01",
        payload={"quantity": 10},
    )


@pytest.fixture
def client(empty_ledger) -> Iterator[TestClient]:
    app.dependency_overrides[get_ledger] = lambda: empty_ledger
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_ledger, None)


def _seqs(db_session) -> list[int]:
    return list(db_session.scalars(select(ProvenanceRecord.seq).order_by(ProvenanceRecord.seq)))


def _tamper_payload(db_session, seq: int) -> None:
    """What an insider with database access would do: switch the guard off,
    edit the row, switch it back on."""
    db_session.execute(text("ALTER TABLE provenance_records DISABLE TRIGGER no_update"))
    db_session.execute(
        text("UPDATE provenance_records SET payload = '{\"quantity\": 999999}' WHERE seq = :s"),
        {"s": seq},
    )
    db_session.execute(text("ALTER TABLE provenance_records ENABLE TRIGGER no_update"))


# ── /ledger/verify ────────────────────────────────────────────────────


def test_an_untouched_chain_verifies_over_http(client, empty_ledger) -> None:
    empty_ledger.anchor_events([_custody(d) for d in range(5)])
    body = client.get("/ledger/verify").json()
    assert body["valid"] is True
    assert body["records_checked"] == 5
    assert body["height"] == 5
    assert len(body["tip"]) == 64


def test_tampering_is_caught_and_the_record_named(client, empty_ledger, db_session) -> None:
    empty_ledger.anchor_events([_custody(d) for d in range(6)])
    target = _seqs(db_session)[3]
    _tamper_payload(db_session, target)

    body = client.get("/ledger/verify").json()
    assert body["valid"] is False
    assert body["broken_at_seq"] == target
    assert "edited" in body["reason"]


def test_verification_can_be_scoped_to_a_range(client, empty_ledger, db_session) -> None:
    empty_ledger.anchor_events([_custody(d) for d in range(6)])
    seqs = _seqs(db_session)
    _tamper_payload(db_session, seqs[-1])

    # The range before the edited record is still intact...
    head = client.get("/ledger/verify", params={"start": seqs[0], "end": seqs[2]}).json()
    assert head["valid"] is True and head["records_checked"] == 3
    # ...while the full walk is not.
    assert client.get("/ledger/verify").json()["valid"] is False


def test_an_inverted_range_is_rejected(client) -> None:
    assert client.get("/ledger/verify", params={"start": 9, "end": 3}).status_code == 422


# ── /ledger/proof/{seq} ───────────────────────────────────────────────


def test_a_closed_block_returns_a_proof_a_client_can_recheck(
    client, empty_ledger, db_session
) -> None:
    empty_ledger.anchor_events([_custody(d) for d in range(settings.merkle_interval * 2)])
    anchored = db_session.scalars(
        select(ProvenanceRecord.seq).where(ProvenanceRecord.merkle_root.isnot(None))
    ).first()
    assert anchored is not None

    response = client.get(f"/ledger/proof/{anchored}")
    assert response.status_code == 200
    body = response.json()
    assert body["verified"] is True
    assert {step["side"] for step in body["proof"]} <= {"L", "R"}
    # Independently re-run the check from the JSON alone, as an auditor would.
    proof = [(step["hash"], step["side"]) for step in body["proof"]]
    assert merkle.verify_inclusion(body["record_hash"], proof, body["merkle_root"])
    # A different record hash must not verify against the same path.
    assert not merkle.verify_inclusion("0" * 64, proof, body["merkle_root"])


def test_an_open_block_has_no_proof_yet(client, empty_ledger, db_session) -> None:
    # Postgres sequences never rewind, so the first seq can land anywhere in a
    # block. Two records guarantee at least one that does not close a block.
    empty_ledger.anchor_events([_custody(1), _custody(2)])
    seq = next(s for s in _seqs(db_session) if s % settings.merkle_interval != 0)
    assert client.get(f"/ledger/proof/{seq}").status_code == 409


def test_an_unknown_record_is_404(client) -> None:
    assert client.get("/ledger/proof/999999999").status_code == 404


# ── /ledger/provenance and /ledger/fingerprint ────────────────────────


def test_provenance_returns_the_injected_trail(client, empty_ledger) -> None:
    empty_ledger.anchor_events([_custody(d, "BATCH-0002") for d in range(3)])
    body = client.get("/ledger/provenance/BATCH-0002").json()
    assert body["records"] == 3
    assert [r["sim_day"] for r in body["trace"]] == [0, 1, 2]


def _real_fingerprint(db_session, batch_id: str) -> str:
    b = db_session.get(Batch, batch_id)
    return compute_batch_fingerprint(
        b.batch_id, b.drug_id, b.manufacturer_id, b.mfg_date, b.expiry_date, b.quantity
    )


def test_a_genuine_fingerprint_is_authentic(client, db_session) -> None:
    fp = _real_fingerprint(db_session, "BATCH-0001")
    body = client.post(
        "/ledger/fingerprint", json={"batch_id": "BATCH-0001", "fingerprint": fp}
    ).json()
    assert body["authentic"] is True


def test_a_wrong_fingerprint_is_flagged(client, db_session) -> None:
    fp = _real_fingerprint(db_session, "BATCH-0001")
    forged = ("0" if fp[0] != "0" else "1") + fp[1:]
    body = client.post(
        "/ledger/fingerprint", json={"batch_id": "BATCH-0001", "fingerprint": forged}
    ).json()
    assert body["authentic"] is False
    assert body["verdict"] == "suspected counterfeit"


def test_an_unknown_batch_is_not_authentic(client) -> None:
    body = client.post(
        "/ledger/fingerprint", json={"batch_id": "BATCH-FAKE", "fingerprint": "a" * 64}
    ).json()
    assert body["authentic"] is False


def test_a_malformed_fingerprint_is_rejected(client) -> None:
    response = client.post(
        "/ledger/fingerprint", json={"batch_id": "BATCH-0001", "fingerprint": "not-hex"}
    )
    assert response.status_code == 422


def test_a_registered_batch_exposes_its_fingerprint(client, db_session) -> None:
    body = client.get("/ledger/batch/BATCH-0001").json()
    assert body["fingerprint"] == _real_fingerprint(db_session, "BATCH-0001")
    assert client.get("/ledger/batch/NOPE").status_code == 404


# ── /ready ────────────────────────────────────────────────────────────


def test_ready_reports_the_database() -> None:
    body = TestClient(app).get("/ready").json()
    assert body["status"] == "ready"
    assert body["ledger_height"] >= 0
