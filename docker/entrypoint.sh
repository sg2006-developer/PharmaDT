#!/bin/sh
# Bring a fresh or existing database to a usable state, then exec the CMD.
#
# Every step is idempotent, so restarting the container is safe:
#   migrate -> no-op when already at head
#   seed    -> skipped when the fixture is present
#   keys    -> only nodes without a public key get one
#   anchor  -> a 365-day run is anchored only when the ledger is empty
#              (set BOOTSTRAP_LEDGER=false to skip)
set -e

alembic upgrade head

python - <<'PY'
from sqlalchemy import select

from pharmadt.core.db import session_scope
from pharmadt.core.models import Drug
from pharmadt.core.seed import seed

with session_scope() as s:
    present = s.scalar(select(Drug).limit(1)) is not None
print("seed: fixture already present" if present else f"seed: {seed()}")
PY

python -m pharmadt.ledger.keyring

if [ "${BOOTSTRAP_LEDGER:-true}" = "true" ]; then
    height=$(python -c "from pharmadt.ledger.chain import HashChainLedger; print(HashChainLedger().height())")
    if [ "$height" = "0" ]; then
        echo "ledger: empty, anchoring one simulated year of custody events"
        python -m pharmadt.twin.simulation --anchor
    else
        echo "ledger: $height records already anchored"
    fi
fi

exec "$@"
