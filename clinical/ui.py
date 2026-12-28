"""Localhost-only stdlib HTTP server for the CohortGuard web UI.

Security guarantees:
- Binds strictly to 127.0.0.1 (never 0.0.0.0 or a public interface).
- Validates the Host header against the bound loopback host:port (anti-DNS-rebinding).
- Rejects cross-site Fetch Metadata requests (Sec-Fetch-Site: cross-site).
- POST API endpoints accept application/json only (415 otherwise) with bounded bodies.
- /api/query always calls query_counts(..., audit_enabled=True); no audit toggle exists.
- /api/attack runs on isolated temporary copies of clean.duckdb so real audit history
  is never consumed or modified.
- Serves static assets with strict CSP (no external origins, no inline scripts/styles).
"""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple

import duckdb

from clinical.api import get_db_metadata, query_counts
from clinical.attack import run_differencing_attack
from clinical.cohort import QuerySpecError, load_spec_file
from clinical.privacy import DB_FILENAME

STATIC_DIR = Path(__file__).resolve().parent / "ui_static"
DEFAULT_RESEARCH_SPEC = Path(__file__).resolve().parent.parent / "specs" / "research_question.json"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_BODY_BYTES = 16384
MIN_CATALOG_PATIENTS = 10
_ATTACK_LOCK = threading.Lock()

STATIC_FILES: Dict[str, Tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/ask": ("ask.html", "text/html; charset=utf-8"),
    "/attack": ("attack.html", "text/html; charset=utf-8"),
    "/how-it-works": ("how.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}

CSP_HEADER = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self'; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


def load_ui_info(db_dir: Path) -> Dict[str, Any]:
    """Return non-identifying pipeline summary and safe dropdown catalog (>=10 patients each)."""
    db_path = db_dir / DB_FILENAME
    if not db_path.is_file():
        return {"status": "error", "reason": "Clean database not found."}

    conn = duckdb.connect(str(db_path), read_only=True)
    try:
        _, patient_count = get_db_metadata(conn)
        meta_rows = dict(conn.execute("SELECT key, value FROM metadata").fetchall())
        date_shifted = meta_rows.get("date_shifted", "false") == "true"

        dx_rows = conn.execute(
            """
            SELECT code, COALESCE(MAX(description), code) AS label
            FROM conditions
            GROUP BY code
            HAVING COUNT(DISTINCT patient_id) >= ?
            ORDER BY CASE WHEN code = '44054006' THEN 0 ELSE 1 END, label, code
            LIMIT 60
            """,
            [MIN_CATALOG_PATIENTS],
        ).fetchall()

        drug_rows = conn.execute(
            """
            SELECT ingredient
            FROM first_drug_use
            GROUP BY ingredient
            HAVING COUNT(DISTINCT patient_id) >= ?
            ORDER BY CASE WHEN ingredient = 'metformin' THEN 0 ELSE 1 END, ingredient
            LIMIT 80
            """,
            [MIN_CATALOG_PATIENTS],
        ).fetchall()

        lab_rows = conn.execute(
            """
            SELECT code, COALESCE(MAX(description), code) AS label, COALESCE(MAX(unit), '') AS unit
            FROM observations
            WHERE value_num IS NOT NULL
            GROUP BY code
            HAVING COUNT(DISTINCT patient_id) >= ?
            ORDER BY CASE WHEN code = '4548-4' THEN 0 ELSE 1 END, label, code
            LIMIT 60
            """,
            [MIN_CATALOG_PATIENTS],
        ).fetchall()
    finally:
        conn.close()

    run_report: Dict[str, Any] | None = None
    report_path = db_dir / "run_report.json"
    if report_path.is_file():
        try:
            loaded = json.loads(report_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw_unmapped_count = loaded.get("unmapped_drug_description_count")
                if isinstance(raw_unmapped_count, int) and not isinstance(raw_unmapped_count, bool):
                    unmapped_count = raw_unmapped_count
                else:
                    legacy_unmapped = loaded.get("unmapped_drug_descriptions")
                    unmapped_count = len(legacy_unmapped) if isinstance(legacy_unmapped, list) else 0
                run_report = {
                    "date_shifted": loaded.get("date_shifted", date_shifted),
                    "files": loaded.get("files", {}),
                    "unmapped_drug_description_count": unmapped_count,
                    "multi_unit_loinc_codes": loaded.get("multi_unit_loinc_codes", {}),
                    "research_question_comparison": loaded.get("research_question_comparison", {}),
                }
        except (OSError, json.JSONDecodeError):
            run_report = None

    return {
        "status": "ok",
        "patient_count": patient_count,
        "date_shifted": date_shifted,
        "run_report": run_report,
        "catalog": {
            "diagnoses": [{"code": str(c), "description": str(d)} for c, d in dx_rows],
            "drugs": [str(r[0]) for r in drug_rows],
            "labs": [
                {"code": str(c), "description": str(d), "unit": str(u)}
                for c, d, u in lab_rows
            ],
        },
    }


def run_attack_demo_isolated(db_dir: Path) -> Dict[str, Any]:
    """Run the real differencing attacker with audit off and on against temporary DB copies."""
    db_path = db_dir / DB_FILENAME
    if not db_path.is_file():
        return {"status": "error", "reason": "Clean database not found."}

    with tempfile.TemporaryDirectory(prefix="cohortguard_ui_off_") as tmp_off:
        shutil.copy2(db_path, Path(tmp_off) / DB_FILENAME)
        without_auditor = run_differencing_attack(Path(tmp_off), audit_enabled=False)

    with tempfile.TemporaryDirectory(prefix="cohortguard_ui_on_") as tmp_on:
        shutil.copy2(db_path, Path(tmp_on) / DB_FILENAME)
        with_auditor = run_differencing_attack(Path(tmp_on), audit_enabled=True)
        post_attack_research: Dict[str, Any]
        if DEFAULT_RESEARCH_SPEC.is_file():
            try:
                spec = load_spec_file(DEFAULT_RESEARCH_SPEC)
                post_attack_research = query_counts(Path(tmp_on), spec, audit_enabled=True)
            except QuerySpecError as exc:
                post_attack_research = {"status": "refused", "reason": str(exc)}
        else:
            post_attack_research = {"status": "error", "reason": "Research query spec not found."}

    return {
        "status": "ok",
        "isolated_copies": True,
        "without_auditor": without_auditor,
        "with_auditor": with_auditor,
        "post_attack_research_query": post_attack_research,
    }


def _make_handler(db_dir: Path, allowed_hosts: set[str]):
    class CohortGuardHandler(BaseHTTPRequestHandler):
        server_version = "CohortGuard"
        sys_version = ""

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            # Silence request logging to keep console clean and avoid echoing query paths.
            return

        def _send_security_headers(self) -> None:
            self.send_header("Content-Security-Policy", CSP_HEADER)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Permissions-Policy", "camera=(), geolocation=(), microphone=()")
            self.send_header("Vary", "Sec-Fetch-Dest, Sec-Fetch-Mode, Sec-Fetch-Site")

        def _send_json(self, code: int, payload: Dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self._send_security_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self._send_security_headers()
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _check_host_and_fetch_site(self) -> bool:
            host = (self.headers.get("Host") or "").strip().lower()
            if host not in allowed_hosts:
                self._send_json(HTTPStatus.FORBIDDEN, {"status": "refused", "reason": "Invalid Host header."})
                return False
            fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if fetch_site == "cross-site":
                self._send_json(HTTPStatus.FORBIDDEN, {"status": "refused", "reason": "Cross-site request refused."})
                return False
            return True

        def _read_json_body(self) -> Tuple[bool, Any]:
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                self._send_json(
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                    {"status": "refused", "reason": "Requests must use Content-Type: application/json."},
                )
                return False, None

            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"status": "refused", "reason": "Missing Content-Length header."})
                return False, None
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"status": "refused", "reason": "Invalid Content-Length header."})
                return False, None
            if length < 0 or length > MAX_BODY_BYTES:
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    {"status": "refused", "reason": "Request body too large."},
                )
                return False, None

            raw = self.rfile.read(length) if length > 0 else b""
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(HTTPStatus.BAD_REQUEST, {"status": "refused", "reason": "Request body must be valid JSON."})
                return False, None
            return True, data

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_host_and_fetch_site():
                return
            path = self.path.split("?", 1)[0]
            if path in STATIC_FILES:
                fname, ctype = STATIC_FILES[path]
                asset = STATIC_DIR / fname
                if not asset.is_file():
                    self._send_json(HTTPStatus.NOT_FOUND, {"status": "error", "reason": "Asset not found."})
                    return
                self._send_bytes(HTTPStatus.OK, asset.read_bytes(), ctype)
                return
            if path == "/api/info":
                info = load_ui_info(db_dir)
                code = HTTPStatus.OK if info.get("status") == "ok" else HTTPStatus.NOT_FOUND
                self._send_json(code, info)
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"status": "error", "reason": "Not found."})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_host_and_fetch_site():
                return
            path = self.path.split("?", 1)[0]
            if path not in ("/api/query", "/api/attack"):
                self._send_json(HTTPStatus.NOT_FOUND, {"status": "error", "reason": "Not found."})
                return

            ok, payload = self._read_json_body()
            if not ok:
                return
            if not isinstance(payload, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"status": "refused", "reason": "JSON body must be an object."})
                return

            if path == "/api/query":
                # Always enforce audit_enabled=True; unknown keys (including "audit") are rejected.
                res = query_counts(db_dir, payload, audit_enabled=True)
                if res["status"] == "ok":
                    self._send_json(HTTPStatus.OK, res)
                elif res["status"] == "refused":
                    self._send_json(HTTPStatus.FORBIDDEN, res)
                else:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, res)
                return

            if path == "/api/attack":
                if len(payload) != 0:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"status": "refused", "reason": "Attack demo accepts an empty JSON object only."},
                    )
                    return
                if not _ATTACK_LOCK.acquire(blocking=False):
                    self._send_json(
                        HTTPStatus.TOO_MANY_REQUESTS,
                        {"status": "refused", "reason": "An attack demo is already running. Please wait and try again."},
                    )
                    return
                try:
                    res = run_attack_demo_isolated(db_dir)
                finally:
                    _ATTACK_LOCK.release()
                code = HTTPStatus.OK if res.get("status") == "ok" else HTTPStatus.INTERNAL_SERVER_ERROR
                self._send_json(code, res)
                return

        def do_PUT(self) -> None:  # noqa: N802
            self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, {"status": "refused", "reason": "Method not allowed."})

        def do_DELETE(self) -> None:  # noqa: N802
            self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, {"status": "refused", "reason": "Method not allowed."})

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, {"status": "refused", "reason": "Method not allowed."})

    return CohortGuardHandler


def create_server(db_dir: Path, *, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer bound strictly to 127.0.0.1."""
    server = ThreadingHTTPServer((DEFAULT_HOST, port), _make_handler(db_dir, set()))
    actual_port = int(server.server_address[1])
    allowed_hosts = {
        f"127.0.0.1:{actual_port}",
        f"localhost:{actual_port}",
    }
    server.RequestHandlerClass = _make_handler(db_dir, allowed_hosts)
    return server


def serve_ui(db_dir: Path, *, port: int = DEFAULT_PORT) -> int:
    db_path = db_dir / DB_FILENAME
    if not db_path.is_file():
        raise FileNotFoundError(f"Clean database not found at {db_path}")

    server = create_server(db_dir, port=port)
    actual_port = int(server.server_address[1])
    url = f"http://{DEFAULT_HOST}:{actual_port}/"
    print(f"CohortGuard UI running on {url} (bound to 127.0.0.1 only, Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping CohortGuard UI.")
    finally:
        server.server_close()
    return 0
