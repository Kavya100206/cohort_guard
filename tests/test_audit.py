"""Tests for the Audit Expert Gram-Schmidt linear-algebra query auditor."""

from __future__ import annotations

import csv
import multiprocessing
import tempfile
import unittest
from pathlib import Path

import numpy as np

import duckdb

from clinical.api import get_db_metadata
from clinical.attack import run_differencing_attack
from clinical.audit import (
    AUDIT_STATE_FILENAME,
    check_and_record_query,
    check_vector_against_basis,
    init_basis,
    load_audit_state,
)
from clinical.ingest import ingest_folder
from clinical.normalize import normalize_staged
from clinical.privacy import DB_FILENAME, write_clean_duckdb


def _concurrent_audit_worker(args: tuple[str, str, list[str], list[str]]) -> bool:
    db_dir_s, ds_hash, all_ids, matched = args
    allowed, _ = check_and_record_query(Path(db_dir_s), ds_hash, all_ids, matched)
    return allowed


class TestAuditorMath(unittest.TestCase):
    def test_four_patient_hand_example(self) -> None:
        Q = init_basis(4)
        # Asking [1,1,1,0] immediately solves patient 3 via all-ones - q.
        ok, Q_after = check_vector_against_basis(Q, np.array([1, 1, 1, 0], dtype=float))
        self.assertFalse(ok)
        self.assertEqual(Q_after.shape[1], 1)

        # Asking [1,1,0,0] leaves pairs unsolvable -> allowed.
        ok, Q = check_vector_against_basis(Q, np.array([1, 1, 0, 0], dtype=float))
        self.assertTrue(ok)
        self.assertEqual(Q.shape[1], 2)

        # Asking [1,0,1,0] gives rank 3, still each row norm squared is 0.75 < 1 -> allowed.
        ok, Q = check_vector_against_basis(Q, np.array([1, 0, 1, 0], dtype=float))
        self.assertTrue(ok)
        self.assertEqual(Q.shape[1], 3)

        # Asking [0,1,1,0] gives rank 4 -> solves every single patient -> refused!
        ok, Q_after = check_vector_against_basis(Q, np.array([0, 1, 1, 0], dtype=float))
        self.assertFalse(ok)
        self.assertEqual(Q_after.shape[1], 3)

    def test_repeated_query_allowed_without_rank_growth(self) -> None:
        Q = init_basis(6)
        v = np.array([1, 1, 1, 0, 0, 0], dtype=float)
        ok, Q1 = check_vector_against_basis(Q, v)
        self.assertTrue(ok)
        self.assertEqual(Q1.shape[1], 2)

        # Repeating exact same vector adds zero information -> allowed, rank stays 2.
        ok, Q2 = check_vector_against_basis(Q1, v)
        self.assertTrue(ok)
        self.assertEqual(Q2.shape[1], 2)

        # Complement 1 - v is also already in span(Q1) -> allowed, rank stays 2.
        ok, Q3 = check_vector_against_basis(Q2, 1.0 - v)
        self.assertTrue(ok)
        self.assertEqual(Q3.shape[1], 2)

    def test_pair_attack_refused(self) -> None:
        all_ids = [f"pt_{i:02d}" for i in range(30)]
        q1 = all_ids[:15]
        q2 = all_ids[:14]  # differs by 1 patient -> isolates pt_14
        with tempfile.TemporaryDirectory() as td:
            db_dir = Path(td)
            ok1, _ = check_and_record_query(db_dir, "hash-a", all_ids, q1)
            self.assertTrue(ok1)
            ok2, reason2 = check_and_record_query(db_dir, "hash-a", all_ids, q2)
            self.assertFalse(ok2)
            self.assertIn("auditor", (reason2 or "").lower())

    def test_three_query_chain_missed_by_pairwise_check(self) -> None:
        # 7 patients:
        #   q1 = {0,1,2}, q2 = {0,3,4}, q3 = {0,5,6}
        # Every pair has set differences |q_i \ q_j| == 2 and |q_j \ q_i| == 2 (pairwise check passes!).
        # Yet q1 + q2 + q3 - all_ones == 2 * e_0, uniquely solving patient 0.
        q1 = np.array([1, 1, 1, 0, 0, 0, 0], dtype=float)
        q2 = np.array([1, 0, 0, 1, 1, 0, 0], dtype=float)
        q3 = np.array([1, 0, 0, 0, 0, 1, 1], dtype=float)
        for a, b in [(q1, q2), (q1, q3), (q2, q3)]:
            self.assertEqual(int(np.sum((a == 1) & (b == 0))), 2)
            self.assertEqual(int(np.sum((a == 0) & (b == 1))), 2)
        self.assertTrue(np.allclose(q1 + q2 + q3 - np.ones(7), np.array([2, 0, 0, 0, 0, 0, 0])))

        Q = init_basis(7)
        ok1, Q = check_vector_against_basis(Q, q1)
        self.assertTrue(ok1)
        ok2, Q = check_vector_against_basis(Q, q2)
        self.assertTrue(ok2)
        ok3, Q_after = check_vector_against_basis(Q, q3)
        self.assertFalse(ok3)
        self.assertEqual(Q_after.shape[1], 3)

    def test_dataset_hash_mismatch_refuses(self) -> None:
        all_ids = [f"pt_{i:02d}" for i in range(20)]
        with tempfile.TemporaryDirectory() as td:
            db_dir = Path(td)
            ok, _ = check_and_record_query(db_dir, "hash-1", all_ids, all_ids[:10])
            self.assertTrue(ok)
            self.assertTrue((db_dir / AUDIT_STATE_FILENAME).is_file())
            ok2, reason = check_and_record_query(db_dir, "hash-2", all_ids, all_ids[:10])
            self.assertFalse(ok2)
            self.assertIn("different dataset hash", (reason or "").lower())

    def test_attack_blocked_with_audit_on(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td) / "data"
            out_dir = Path(td) / "out"
            data_dir.mkdir()
            out_dir.mkdir()
            with (data_dir / "patients.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["Id", "BIRTHDATE", "DEATHDATE", "STATE"])
                for i in range(40):
                    w.writerow([f"p-{i:03d}", "1980-01-01", "", "MA"])
            with (data_dir / "conditions.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
                for i in range(25):
                    w.writerow(["2015-01-01", "", f"p-{i:03d}", "44054006", "Diabetes"])
            with (data_dir / "medications.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
                w.writerow(["2016-01-01T00:00:00Z", "", "p-000", "860975", "Metformin hydrochloride 500 MG"])
            with (data_dir / "observations.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"])
                for i in range(40):
                    val = round(5.1 + 0.1 * i, 1)
                    w.writerow(["2016-02-01T00:00:00Z", f"p-{i:03d}", "4548-4", "HbA1c", str(val), "%"])

            norm = normalize_staged(ingest_folder(data_dir))
            write_clean_duckdb(norm, out_dir / DB_FILENAME, b"atk-salt")

            res = run_differencing_attack(out_dir, audit_enabled=True)
            self.assertEqual(res["status"], "blocked")
            self.assertGreaterEqual(res["auditor_refusals"], 1)
            # Confirm persisted basis never solved any patient.
            conn = duckdb.connect(str(out_dir / DB_FILENAME), read_only=True)
            try:
                ds_hash, _ = get_db_metadata(conn)
            finally:
                conn.close()
            Q = load_audit_state(out_dir, ds_hash, 40)
            row_norms = np.einsum("ij,ij->i", Q, Q)
            self.assertTrue(bool(np.all(row_norms < 1.0 - 1e-9)))

    def test_concurrent_pair_attack_serialized_by_lock(self) -> None:
        all_ids = [f"pt_{i:02d}" for i in range(40)]
        q1 = all_ids[:20]
        q2 = all_ids[:19]  # differs by 1 patient from q1
        with tempfile.TemporaryDirectory() as td:
            ctx = multiprocessing.get_context("spawn")
            with ctx.Pool(2) as pool:
                outcomes = pool.map(
                    _concurrent_audit_worker,
                    [
                        (td, "lock-hash", all_ids, q1),
                        (td, "lock-hash", all_ids, q2),
                    ],
                )
            self.assertEqual(sum(1 for ok in outcomes if ok), 1)
            Q = load_audit_state(Path(td), "lock-hash", 40)
            row_norms = np.einsum("ij,ij->i", Q, Q)
            self.assertTrue(bool(np.all(row_norms < 1.0 - 1e-9)))


if __name__ == "__main__":
    unittest.main()
