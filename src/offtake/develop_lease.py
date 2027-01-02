"""The per-identity develop store lease (add-ha-control-plane D5).

One execution per identity across processes and replicas: a request takes
``<root>/control-plane/leases/develop/<subject>.json`` through
``create_if_absent`` and holds it through completion, so two control-plane
processes never run one developer's dbt against one warehouse workspace
simultaneously — the single-writer failure the develop spec's
same-user/different-processes scenario pins. An expired lease is stealable,
so a crashed holder blocks its identity for at most one lease TTL
(:data:`LEASE_TTL`); release is an owner-checked best-effort delete — a
failed release simply becomes that TTL, never an error out of a ``finally``.
Acquisition polls inside the caller's existing deadline and raises
:class:`LeaseTimeout` when the window closes, so the caller keeps the
unchanged 504 ``execution_timeout`` semantics. Store failures are never
swallowed: ``ArtifactStoreError``/``OSError`` propagate (design D6).
"""

from __future__ import annotations

import hashlib
import re
import time
import uuid
from dataclasses import dataclass

from . import artifacts, documents

LEASE_DIR = "control-plane/leases/develop"
LEASE_TTL = 180.0  # > the 120s longest execution + margin (design D5)
_POLL = 0.05  # retry interval, scaled down to the remaining window

_SAFE_SUBJECT = re.compile(r"[A-Za-z0-9_.@-]+")


class LeaseTimeout(TimeoutError):
    """The request's deadline closed before the lease could be taken."""


def _lease_key(subject: str) -> str:
    """One safe path segment for ``subject``: itself when it already is one.

    Never raises and never traverses: subjects containing ``/``, ``..``
    (beyond the exact dot segments), spaces, or non-ASCII fold to a stable
    sha256 hex segment, which cannot collide with the safe form in practice.
    """
    if _SAFE_SUBJECT.fullmatch(subject) and subject not in (".", ".."):
        return subject
    return hashlib.sha256(subject.encode("utf-8")).hexdigest()


def _document(owner: str) -> dict[str, str | float]:
    return {"owner": owner, "expires_at": time.time() + LEASE_TTL}


def _expired(document: dict) -> bool:
    expires = document.get("expires_at")
    return isinstance(expires, int | float) and expires <= time.time()


@dataclass(frozen=True)
class Lease:
    """One held lease: ``owner`` makes release precise across steals."""

    root: str
    key: str
    owner: str

    def release(self) -> None:
        """Owner-checked best-effort delete; never raises (runs in a ``finally``)."""
        try:
            current = documents.get(self.root, self.key)
            if current is not None and current.get("owner") == self.owner:
                documents.delete(self.root, self.key)
        except (OSError, artifacts.ArtifactStoreError, documents.CorruptDocument):
            pass  # the un-released lease expires by TTL; never mask the request's outcome


def acquire(subject: str, deadline: float) -> Lease:
    """Take the identity's lease, retrying until ``deadline`` (monotonic).

    Every attempt is a conditional write: ``create_if_absent`` decides the
    common race, and an expired lease is taken over with ``update_if``
    against the version just read, so a concurrent steal has exactly one
    winner and a fresh lease is never clobbered. Raises
    :class:`LeaseTimeout` when the window closes with the lease still held.
    """
    root = artifacts.artifacts_root()
    key = f"{LEASE_DIR}/{_lease_key(subject)}.json"
    owner = uuid.uuid4().hex
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise LeaseTimeout(f"{subject}: lease not acquired within the request window")
        document = _document(owner)
        try:
            documents.create_if_absent(root, key, document)
            return Lease(root, key, owner)
        except documents.AlreadyExists:
            pass
        try:
            found = documents.get_with_version(root, key)
        except documents.CorruptDocument:
            documents.delete(root, key)  # unreadable garbage would block the identity forever
            continue
        if found is None:
            time.sleep(min(_POLL, remaining))
            continue
        current, version = found
        if _expired(current):
            try:
                documents.update_if(root, key, document, version)  # steal the expired lease
                return Lease(root, key, owner)
            except documents.PreconditionFailed:
                continue  # another stealer won the race; re-read the winner
        time.sleep(min(_POLL, remaining))
