"""Audit Expert linear-algebra query auditor (Chin & Ozsoyoglu, 1982).

Maintains a persistent orthonormal basis Q of all answered 0/1 query vectors
over the N patients (starting from the normalized all-ones vector).
- Uses Classical Gram-Schmidt run TWICE (re-orthogonalization) to control rounding.
- If a candidate vector is already in span(Q) (residual norm <= 1e-9), it adds
  zero new information and is allowed WITHOUT modifying Q.
- Otherwise, appends candidate unit vector u to a copy and checks the squared
  Euclidean norm of every row of [Q | u]. If any row reaches 1 (within 1e-9),
  that patient is uniquely solvable by a linear combination of answered queries:
  the query is refused and Q is unchanged.
- History is persistent, shared across users, and bound to dataset_hash.

Known limits (documented honestly in docs/ONE_PAGER.md):
- Stops exact linear reconstruction only (not 0/1 integer logic, outside knowledge,
  or small groups of size 2..9).
- Data-dependent refusals can leak slightly (simulatable auditing, Kenthapadi et al. 2005).
- Shared history allows one user to consume budget for others.
"""

from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

import numpy as np

if os.name == "nt":
    import msvcrt
else:
    import fcntl

AUDIT_STATE_FILENAME = "audit_state.npz"
AUDIT_LOCK_FILENAME = ".audit_state.lock"
TOL = 1e-9


@contextmanager
def _audit_file_lock(db_dir: Path) -> Iterator[None]:
    """Acquire an exclusive advisory lock around audit state load/check/save (POSIX & Windows)."""
    db_dir.mkdir(parents=True, exist_ok=True)
    lock_path = db_dir / AUDIT_LOCK_FILENAME
    with lock_path.open("a+b") as lock_fh:
        fd = lock_fh.fileno()
        if os.name == "nt":
            lock_fh.seek(0, os.SEEK_END)
            if lock_fh.tell() == 0:
                lock_fh.write(b"\x00")
                lock_fh.flush()
            lock_fh.seek(0)
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock_fh.seek(0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)


class AuditStateError(RuntimeError):
    """Raised when persistent audit state is corrupted or tied to a different dataset."""


def init_basis(num_patients: int) -> np.ndarray:
    """Initialize orthonormal basis Q with the normalized all-ones vector."""
    if num_patients <= 0:
        raise ValueError("num_patients must be positive.")
    ones = np.ones((num_patients, 1), dtype=np.float64)
    return ones / np.linalg.norm(ones)


def orthogonalize_twice(Q: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Project out span(Q) from v using Gram-Schmidt run twice for numerical stability."""
    r = v.astype(np.float64, copy=True)
    for _ in range(2):
        proj = Q.T @ r
        r = r - Q @ proj
    return r


def check_vector_against_basis(
    Q: np.ndarray,
    v: np.ndarray,
    *,
    tol: float = TOL,
) -> Tuple[bool, np.ndarray]:
    """Check whether answering 0/1 vector v reveals any individual patient.

    Returns (allowed, next_Q).
    - If allowed and v adds new information, next_Q has one extra orthonormal column.
    - If v is already in span(Q) (residual norm <= tol), returns (True, Q) unchanged.
    - If any patient becomes exactly solvable (row squared norm >= 1 - tol),
      returns (False, Q) unchanged.
    """
    r = orthogonalize_twice(Q, v)
    norm_r = float(np.linalg.norm(r))
    if norm_r <= tol:
        # Repeated query or exact linear combination already in span(Q).
        return True, Q

    u = r / norm_r
    # Squared norm of each row i of [Q | u] equals sum_j Q[i,j]^2 + u[i]^2.
    row_norms_sq = np.einsum("ij,ij->i", Q, Q) + (u * u)
    if bool(np.any(row_norms_sq >= 1.0 - tol)):
        return False, Q

    next_Q = np.column_stack((Q, u))
    return True, next_Q


def load_audit_state(db_dir: Path, dataset_hash: str, num_patients: int) -> np.ndarray:
    """Load persisted basis Q bound to dataset_hash, or initialize if absent."""
    path = db_dir / AUDIT_STATE_FILENAME
    if not path.is_file():
        return init_basis(num_patients)

    try:
        with np.load(str(path), allow_pickle=False) as data:
            stored_hash = str(data["dataset_hash"].item())
            Q = np.array(data["Q"], dtype=np.float64)
    except Exception as exc:
        raise AuditStateError("Failed to read persistent audit state.") from exc

    if stored_hash != dataset_hash:
        raise AuditStateError(
            "Audit state belongs to a different dataset hash. Use a fresh output directory or remove audit_state.npz explicitly."
        )
    if Q.ndim != 2 or Q.shape[0] != num_patients or Q.shape[1] < 1:
        raise AuditStateError("Audit state matrix shape does not match dataset.")
    return Q


def save_audit_state(db_dir: Path, dataset_hash: str, Q: np.ndarray) -> None:
    """Atomically persist basis Q and its dataset_hash."""
    db_dir.mkdir(parents=True, exist_ok=True)
    target = db_dir / AUDIT_STATE_FILENAME
    fd, tmp_name = tempfile.mkstemp(dir=str(db_dir), prefix=".audit_", suffix=".npz")
    os.close(fd)
    try:
        np.savez(tmp_name, dataset_hash=np.array(dataset_hash), Q=Q)
        os.replace(tmp_name, str(target))
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def build_indicator_vector(all_patient_ids: List[str], matched_ids: List[str]) -> np.ndarray:
    """Construct the 0/1 indicator vector over all_patient_ids (same deterministic order)."""
    matched_set = set(matched_ids)
    return np.fromiter((1.0 if pid in matched_set else 0.0 for pid in all_patient_ids), dtype=np.float64, count=len(all_patient_ids))


def check_and_record_query(
    db_dir: Path,
    dataset_hash: str,
    all_patient_ids: List[str],
    matched_ids: List[str],
) -> Tuple[bool, Optional[str]]:
    """Public auditor hook called by `clinical.api.query_counts`."""
    with _audit_file_lock(db_dir):
        try:
            Q = load_audit_state(db_dir, dataset_hash, len(all_patient_ids))
        except AuditStateError as exc:
            return False, f"Auditor refused query: {exc}"

        v = build_indicator_vector(all_patient_ids, matched_ids)
        allowed, next_Q = check_vector_against_basis(Q, v)
        if not allowed:
            return (
                False,
                "Disclosure auditor refused query: combining it with prior answers would uniquely solve a patient.",
            )

        if next_Q is not Q:
            save_audit_state(db_dir, dataset_hash, next_Q)
        elif not (db_dir / AUDIT_STATE_FILENAME).is_file():
            save_audit_state(db_dir, dataset_hash, Q)

        return True, None
