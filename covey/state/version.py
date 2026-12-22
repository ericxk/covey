"""The state service's numbers (docs/state-service.md): the service's version, the protocol a client of this release
speaks, the protocols the service answers and the version of its tables.

A Manager or Bridge of another release reads them from a release's copy of this file as text (service/state_host.py
``release_numbers``), never by importing it: the numbers are plain integer assignments for that. ``SERVICE_VERSION`` goes
up by one whenever the service's code (``SOURCES``) changes, never down: tests/test_structure.py binds it to their
digest in tests/golden/state_service.json, so a change without the bump fails there. A launcher replaces a running
service only by a larger number. Standard library only."""

SERVICE_VERSION = 6
CLIENT_PROTO = 2
# The protocols the service answers: widened for a new client, narrowed only with a ``# compat:`` line saying until when.
PROTO_MIN = 1
PROTO_MAX = 3
# The tables' version (schema.py MIGRATIONS): only up. A service that finds a newer one leaves it alone (exit 77).
SCHEMA_VERSION = 3
# The files of covey/state the service runs: what SERVICE_VERSION stands for (client.py and cli.py are not the service).
SOURCES = (
    "version.py",
    "fs.py",
    "place.py",
    "wire.py",
    "schema.py",
    "lease.py",
    "wal_ship.py",
    "recover.py",
    "db.py",
    "ops.py",
    "server.py",
)
