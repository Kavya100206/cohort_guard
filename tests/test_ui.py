"""Tests for the localhost-only CohortGuard stdlib web UI server."""

from __future__ import annotations

import csv
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from clinical.audit import AUDIT_STATE_FILENAME
from clinical.cli import build_parser
from clinical.ingest import ingest_folder
from clinical.normalize import normalize_staged
from clinical.privacy import DB_FILENAME, write_clean_duckdb
from clinical.ui import create_server


def _build_ui_fixture(out_dir: Path) -> None:
    data_dir = out_dir / "_raw_tmp"
    data_dir.mkdir(parents=True, exist_ok=True)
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
        # Rare 1-patient condition must NOT appear in /api/info catalog.
        w.writerow(["2015-01-01", "", "p-000", "99999999", "UltraRareCondition"])
    with (data_dir / "medications.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["START", "STOP", "PATIENT", "CODE", "DESCRIPTION"])
        for i in range(25):
            w.writerow(["2016-01-01T00:00:00Z", "", f"p-{i:03d}", "860975", "Metformin 500 MG"])
    with (data_dir / "observations.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["DATE", "PATIENT", "CODE", "DESCRIPTION", "VALUE", "UNITS"])
        for i in range(40):
            w.writerow(["2016-02-01T00:00:00Z", f"p-{i:03d}", "4548-4", "Hemoglobin A1c", str(round(5.1 + 0.1 * i, 1)), "%"])

    norm = normalize_staged(ingest_folder(data_dir))
    write_clean_duckdb(norm, out_dir / DB_FILENAME, b"ui-test-salt")
    (out_dir / "run_report.json").write_text(
        json.dumps(
            {
                "status": "ok",
                "date_shifted": False,
                "files": {
                    fname: {
                        "rows_read": acc.rows_read,
                        "kept": acc.kept,
                        "rejected": acc.rejected,
                        "deduplicated": acc.deduplicated,
                        "flagged_by_reason": acc.flagged_by_reason,
                    }
                    for fname, acc in norm.accounting.items()
                },
                "unmapped_drug_description_count": 0,
                "multi_unit_loinc_codes": {},
                "research_question_comparison": {"with_flagged_rows": 25, "without_flagged_rows": 25},
            }
        ),
        encoding="utf-8",
    )


class TestUIServer(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.out_dir = Path(self._td.name)
        _build_ui_fixture(self.out_dir)
        self.server = create_server(self.out_dir, port=0)
        self.host, self.port = self.server.server_address
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self._td.cleanup()

    def _req(self, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        hdrs = {"Host": f"127.0.0.1:{self.port}"}
        if headers:
            hdrs.update(headers)
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = dict(resp.getheaders())
        conn.close()
        return resp.status, resp_headers, data

    def test_binds_loopback_only_and_cli_parses(self) -> None:
        self.assertEqual(self.host, "127.0.0.1")
        args = build_parser().parse_args(["ui", "--db", "./out", "--port", "9001"])
        self.assertEqual(args.command, "ui")
        self.assertEqual(args.db, "./out")
        self.assertEqual(args.port, 9001)

    def test_static_assets_and_csp_headers(self) -> None:
        for route, marker in (
            ("/", b"Expose nobody."),
            ("/ask", b"Ask a cohort question"),
            ("/attack", b"Two legal answers can expose one person."),
            ("/how-it-works", b"From raw CSV to safe count"),
        ):
            status, hdrs, body = self._req("GET", route)
            self.assertEqual(status, 200)
            self.assertIn(b"CohortGuard", body)
            self.assertIn(marker, body)
            if route == "/":
                self.assertIn(b'id="hero-canvas"', body)
                self.assertIn(b"Every answered query is checked against earlier answers", body)
                self.assertNotIn(b"Every query joins a locked orthonormal basis", body)
            self.assertIn("default-src 'none'", hdrs.get("Content-Security-Policy", ""))
            self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(hdrs.get("X-Frame-Options"), "DENY")
            self.assertIn(b"Data credit: Coherent Data Set, MITRE, CC BY 4.0", body)
            self.assertNotIn(b"github.com", body.lower())
            self.assertNotIn(b"GitHub repository", body)
        for asset in ("/styles.css", "/app.js"):
            st, _, abody = self._req("GET", asset)
            self.assertEqual(st, 200)
            self.assertGreater(len(abody), 100)
            low = abody.lower()
            for old_hex in (b"#1e1b4b", b"#f7f8fc", b"#0f9d8a", b"#f2a93b"):
                self.assertNotIn(old_hex, low)

    def test_host_header_and_cross_site_rejected(self) -> None:
        status, _, _ = self._req("GET", "/api/info", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        status2, _, _ = self._req("GET", "/api/info", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status2, 403)

    def test_non_json_post_rejected(self) -> None:
        status, _, _ = self._req(
            "POST",
            "/api/query",
            body=b"filters=bad",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(status, 415)
        status2, _, _ = self._req(
            "POST",
            "/api/attack",
            body=b"x",
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(status2, 415)

    def test_info_hides_rare_codes(self) -> None:
        status, _, raw = self._req("GET", "/api/info")
        self.assertEqual(status, 200)
        info = json.loads(raw)
        self.assertEqual(info["status"], "ok")
        self.assertEqual(info["patient_count"], 40)
        dx_codes = {d["code"] for d in info["catalog"]["diagnoses"]}
        self.assertIn("44054006", dx_codes)
        self.assertNotIn("99999999", dx_codes)

    def test_info_never_exposes_raw_unmapped_drug_descriptions(self) -> None:
        fake_name = "AliceExampleName"
        report_path = self.out_dir / "run_report.json"
        legacy = json.loads(report_path.read_text(encoding="utf-8"))
        legacy.pop("unmapped_drug_description_count", None)
        legacy["unmapped_drug_descriptions"] = [f"{fake_name} Mystery Tablet"]
        report_path.write_text(json.dumps(legacy), encoding="utf-8")

        status, _, raw = self._req("GET", "/api/info")
        self.assertEqual(status, 200)
        text = raw.decode("utf-8")
        self.assertNotIn(fake_name, text)
        self.assertNotIn("unmapped_drug_descriptions", text)
        info = json.loads(text)
        self.assertEqual(info["run_report"]["unmapped_drug_description_count"], 1)

    def test_query_enforces_audit_suppression_and_rejects_audit_toggle(self) -> None:
        # Attempt to pass audit: false must be refused.
        st_toggle, _, raw_toggle = self._req(
            "POST",
            "/api/query",
            body=json.dumps({"audit": False, "filters": [{"type": "diagnosis", "code": "44054006"}]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_toggle, 403)
        self.assertEqual(json.loads(raw_toggle)["status"], "refused")

        # Rare single-patient query refused.
        st_rare, _, raw_rare = self._req(
            "POST",
            "/api/query",
            body=json.dumps({"filters": [{"type": "diagnosis", "code": "99999999"}]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_rare, 403)
        self.assertEqual(json.loads(raw_rare)["status"], "refused")

        # First legal threshold query allowed and persists audit_state.npz.
        st1, _, raw1 = self._req(
            "POST",
            "/api/query",
            body=json.dumps({"filters": [{"type": "lab", "loinc": "4548-4", "op": ">", "value": 6.0}]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st1, 200)
        self.assertEqual(json.loads(raw1), {"status": "ok", "count": 30})
        self.assertTrue((self.out_dir / AUDIT_STATE_FILENAME).is_file())

        # Second query differing by 1 patient refused by always-on auditor.
        st2, _, raw2 = self._req(
            "POST",
            "/api/query",
            body=json.dumps({"filters": [{"type": "lab", "loinc": "4548-4", "op": ">", "value": 6.1}]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st2, 403)
        data2 = json.loads(raw2)
        self.assertEqual(data2["status"], "refused")
        self.assertIn("auditor", data2["reason"].lower())

    def test_attack_demo_isolated_and_does_not_touch_real_audit_state(self) -> None:
        audit_path = self.out_dir / AUDIT_STATE_FILENAME
        self.assertFalse(audit_path.exists())

        st_bad, _, _ = self._req(
            "POST",
            "/api/attack",
            body=json.dumps({"audit": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_bad, 400)

        st, _, raw = self._req(
            "POST",
            "/api/attack",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        data = json.loads(raw)
        self.assertTrue(data["isolated_copies"])
        self.assertEqual(data["without_auditor"]["status"], "leaked")
        self.assertEqual(data["with_auditor"]["status"], "blocked")
        self.assertEqual(data["post_attack_research_query"], {"status": "ok", "count": 18})
        # Real audit history MUST remain untouched!
        self.assertFalse(audit_path.exists())

    def test_attack_page_has_both_side_by_side_panels_and_post_check(self) -> None:
        status, _, body = self._req("GET", "/attack")
        self.assertEqual(status, 200)
        self.assertIn(b'id="attack-compare"', body)
        self.assertIn(b'id="compare-off"', body)
        self.assertIn(b'id="compare-on"', body)
        self.assertIn(b'id="post-attack-result"', body)
        self.assertIn(b'id="story-stage"', body)

    def test_post_attack_result_is_live_and_temp_dirs_are_cleaned_up(self) -> None:
        before_tmp = set(Path(tempfile.gettempdir()).glob("cohortguard_ui_*"))
        fake_res = {"status": "refused", "reason": "Simulated refusal."}
        with mock.patch("clinical.ui.query_counts", return_value=fake_res) as mocked_qc:
            st, _, raw = self._req(
                "POST",
                "/api/attack",
                body=b"{}",
                headers={"Content-Type": "application/json"},
            )
        self.assertEqual(st, 200)
        data = json.loads(raw)
        self.assertEqual(data["post_attack_research_query"], fake_res)
        self.assertTrue(mocked_qc.called)
        self.assertTrue(mocked_qc.call_args.kwargs.get("audit_enabled"))
        after_tmp = set(Path(tempfile.gettempdir()).glob("cohortguard_ui_*"))
        self.assertEqual(after_tmp - before_tmp, set())
        self.assertFalse((self.out_dir / AUDIT_STATE_FILENAME).exists())

    def test_attack_endpoint_blocks_concurrent_double_run(self) -> None:
        from clinical import ui as ui_mod

        self.assertTrue(ui_mod._ATTACK_LOCK.acquire(blocking=False))
        try:
            st, _, raw = self._req(
                "POST",
                "/api/attack",
                body=b"{}",
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 429)
            self.assertEqual(json.loads(raw)["status"], "refused")
        finally:
            ui_mod._ATTACK_LOCK.release()


if __name__ == "__main__":
    unittest.main()
