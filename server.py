#!/usr/bin/env python3
"""Lightweight HTTP server for Sayad Check Extraction (سامانه استخراج اطلاعات چک صیادی)."""

from __future__ import annotations

import base64
import csv
import datetime as dt
import io
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
import threading
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from sayad_parser import (
    OCR_HELPER_PATH,
    build_result_payload,
    extract_check,
    load_env_key,
    start_worker_warmup,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = BASE_DIR / "data"
UPLOADS_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "checks.db"

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic"}
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB per image

_DB_LOCK = threading.Lock()


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    ensure_dirs()
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS checks (
                    id TEXT PRIMARY KEY,
                    filename TEXT NOT NULL,
                    image_name TEXT NOT NULL,
                    sayad_id TEXT NOT NULL DEFAULT '',
                    serial TEXT NOT NULL DEFAULT '',
                    series TEXT NOT NULL DEFAULT '',
                    confidence TEXT NOT NULL DEFAULT 'medium',
                    status TEXT NOT NULL DEFAULT 'pending',
                    validations_json TEXT NOT NULL DEFAULT '{}',
                    header_box_json TEXT NOT NULL DEFAULT 'null',
                    method TEXT NOT NULL DEFAULT '',
                    raw_text TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(checks)").fetchall()
            }
            if "confidence" not in cols:
                conn.execute(
                    "ALTER TABLE checks ADD COLUMN confidence TEXT NOT NULL DEFAULT 'medium'"
                )
            if "header_box_json" not in cols:
                conn.execute(
                    "ALTER TABLE checks ADD COLUMN header_box_json TEXT NOT NULL DEFAULT 'null'"
                )
            if "status" not in cols:
                conn.execute(
                    "ALTER TABLE checks ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'"
                )
            conn.commit()
        finally:
            conn.close()


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "filename": row["filename"],
        "image_url": f"/uploads/{row['image_name']}" if row["image_name"] else "",
        "sayyad_id": row["sayad_id"],
        "serial": row["serial"],
        "series": row["series"],
        "confidence": row["confidence"] or "medium",
        "status": row["status"] or "pending",
        "validations": json.loads(row["validations_json"] or "{}"),
        "header_box": json.loads(row["header_box_json"] or "null"),
        "method": row["method"],
        "raw_text": row["raw_text"],
        "created_at": row["created_at"],
    }


def safe_extension(filename: str, mime_type: str) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext in ALLOWED_EXTENSIONS:
        return ext
    guessed = mimetypes.guess_extension(mime_type or "") or ".jpg"
    if guessed == ".jpe":
        guessed = ".jpg"
    return guessed if guessed in ALLOWED_EXTENSIONS else ".jpg"


def maybe_create_browser_preview(image_path: Path, check_id: str) -> str:
    """Convert HEIC uploads to JPEG so Chrome/Firefox can render zoomed previews."""
    if image_path.suffix.lower() != ".heic":
        return image_path.name
    preview_name = f"{check_id}_preview.jpg"
    preview_path = UPLOADS_DIR / preview_name
    try:
        proc = subprocess.run(
            ["sips", "-s", "format", "jpeg", "-Z", "1800", str(image_path), "--out", str(preview_path)],
            capture_output=True,
            timeout=15,
        )
        if proc.returncode == 0 and preview_path.exists() and preview_path.stat().st_size > 1000:
            return preview_name
    except Exception:  # noqa: BLE001
        pass
    return image_path.name


SELECT_CHECK_COLS = (
    "id, filename, image_name, sayad_id, serial, series, confidence, "
    "status, validations_json, header_box_json, method, raw_text, created_at"
)


class SayadHandler(BaseHTTPRequestHandler):
    server_version = "SayadExtractor/1.3"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send_json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_bytes(self, status: int, content_type: str, data: bytes, filename: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            raise ValueError("بدنه درخواست خالی است.")
        if length > MAX_UPLOAD_BYTES * 2:
            raise ValueError("حجم فایل ارسالی بیش از حد مجاز است.")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _serve_file(self, base: Path, rel_path: str) -> None:
        clean = rel_path.lstrip("/")
        if not clean:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "فایل یافت نشد"})
            return
        target = (base / clean).resolve()
        if not target.is_relative_to(base.resolve()) or not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "فایل یافت نشد"})
            return
        ctype, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif target.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif target.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        self._send_bytes(HTTPStatus.OK, ctype or "application/octet-stream", target.read_bytes())

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            self._serve_file(STATIC_DIR, "index.html")
            return
        if path.startswith("/static/"):
            self._serve_file(STATIC_DIR, path[len("/static/"):])
            return
        if path.startswith("/uploads/"):
            self._serve_file(UPLOADS_DIR, path[len("/uploads/"):])
            return

        if path == "/api/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "local_ocr_available": OCR_HELPER_PATH.exists(),
                    "env_gemini_configured": bool(load_env_key("GEMINI_API_KEY")),
                    "env_openai_configured": bool(load_env_key("OPENAI_API_KEY")),
                },
            )
            return

        if path == "/api/checks":
            with _DB_LOCK:
                conn = get_conn()
                try:
                    rows = conn.execute(
                        f"SELECT {SELECT_CHECK_COLS} FROM checks ORDER BY created_at DESC"
                    ).fetchall()
                finally:
                    conn.close()
            self._send_json(HTTPStatus.OK, {"items": [row_to_dict(r) for r in rows]})
            return

        if path == "/api/export.csv":
            with _DB_LOCK:
                conn = get_conn()
                try:
                    rows = conn.execute(
                        f"SELECT {SELECT_CHECK_COLS} FROM checks ORDER BY created_at DESC"
                    ).fetchall()
                finally:
                    conn.close()
            buf = io.StringIO()
            buf.write("\ufeff")  # UTF-8 BOM for Excel Persian support
            writer = csv.writer(buf)
            writer.writerow(
                [
                    "شناسه صیادی",
                    "سریال چک",
                    "سری چک",
                    "وضعیت ثبت",
                    "سطح اطمینان",
                    "نام فایل",
                    "روش استخراج",
                    "زمان ثبت",
                ]
            )
            for r in rows:
                status_label = "ثبت شده" if r["status"] == "registered" else "در انتظار ثبت"
                writer.writerow(
                    [
                        r["sayad_id"],
                        r["serial"],
                        r["series"],
                        status_label,
                        r["confidence"],
                        r["filename"],
                        r["method"],
                        r["created_at"],
                    ]
                )
            self._send_bytes(
                HTTPStatus.OK,
                "text/csv; charset=utf-8",
                buf.getvalue().encode("utf-8"),
                filename="sayad-checks.csv",
            )
            return

        if path == "/api/export.json":
            with _DB_LOCK:
                conn = get_conn()
                try:
                    rows = conn.execute(
                        f"SELECT {SELECT_CHECK_COLS} FROM checks ORDER BY created_at DESC"
                    ).fetchall()
                finally:
                    conn.close()
            items = [
                {
                    "sayyad_id": r["sayad_id"],
                    "serial": r["serial"],
                    "series": r["series"],
                    "status": r["status"] or "pending",
                    "confidence": r["confidence"],
                    "filename": r["filename"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]
            raw = json.dumps(items, ensure_ascii=False, indent=2).encode("utf-8")
            self._send_bytes(
                HTTPStatus.OK,
                "application/json; charset=utf-8",
                raw,
                filename="sayad-checks.json",
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "مسیر یافت نشد"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/extract":
            try:
                body = self._read_json_body()
                filename = str(body.get("filename") or "check.jpg")
                mime_type = str(body.get("mime_type") or "image/jpeg")
                data_b64 = str(body.get("data_base64") or "")
                if "," in data_b64 and data_b64.startswith("data:"):
                    header, data_b64 = data_b64.split(",", 1)
                    m = re.match(r"data:([^;]+);", header)
                    if m:
                        mime_type = m.group(1)

                image_bytes = base64.b64decode(data_b64, validate=True)
                if not image_bytes:
                    raise ValueError("تصویر خالی است.")
                if len(image_bytes) > MAX_UPLOAD_BYTES:
                    raise ValueError("حجم تصویر نباید بیشتر از ۲۵ مگابایت باشد.")

                check_id = uuid.uuid4().hex[:12]
                ext = safe_extension(filename, mime_type)
                raw_name = f"{check_id}{ext}"
                image_path = UPLOADS_DIR / raw_name
                ensure_dirs()
                image_path.write_bytes(image_bytes)

                display_name = maybe_create_browser_preview(image_path, check_id)

                result = extract_check(
                    image_path=image_path,
                    image_bytes=image_bytes,
                    mime_type=mime_type,
                    mode=str(body.get("mode") or "local"),
                    provider=str(body.get("provider") or "gemini"),
                    api_key=str(body.get("api_key") or ""),
                    model=str(body.get("model") or ""),
                    base_url=str(body.get("base_url") or ""),
                )

                created_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                with _DB_LOCK:
                    conn = get_conn()
                    try:
                        conn.execute(
                            """
                            INSERT INTO checks (
                                id, filename, image_name, sayad_id, serial, series,
                                confidence, status, validations_json, header_box_json, method, raw_text, created_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)
                            """,
                            (
                                check_id,
                                Path(filename).name,
                                display_name,
                                result["sayyad_id"],
                                result["serial"],
                                result["series"],
                                result["confidence"],
                                json.dumps(result["validations"], ensure_ascii=False),
                                json.dumps(result.get("header_box"), ensure_ascii=False),
                                result["method"],
                                result.get("raw_text", ""),
                                created_at,
                            ),
                        )
                        conn.commit()
                        row = conn.execute(
                            f"SELECT {SELECT_CHECK_COLS} FROM checks WHERE id = ?",
                            (check_id,),
                        ).fetchone()
                    finally:
                        conn.close()

                self._send_json(HTTPStatus.OK, {"item": row_to_dict(row)})
            except Exception as exc:  # noqa: BLE001
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if path == "/api/checks/clear":
            with _DB_LOCK:
                conn = get_conn()
                try:
                    conn.execute("DELETE FROM checks")
                    conn.commit()
                finally:
                    conn.close()
            if UPLOADS_DIR.exists():
                for p in UPLOADS_DIR.iterdir():
                    if p.is_file():
                        p.unlink(missing_ok=True)
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "مسیر یافت نشد"})

    def do_PATCH(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        m = re.fullmatch(r"/api/checks/([a-f0-9]+)", parsed.path)
        if not m:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "رکورد یافت نشد"})
            return
        check_id = m.group(1)
        try:
            body = self._read_json_body()
            with _DB_LOCK:
                conn = get_conn()
                try:
                    existing = conn.execute(
                        f"SELECT {SELECT_CHECK_COLS} FROM checks WHERE id = ?",
                        (check_id,),
                    ).fetchone()
                    if not existing:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "چک مورد نظر یافت نشد"})
                        return
                    incoming_sayyad = body.get("sayyad_id", body.get("sayad_id", existing["sayad_id"]))
                    new_status = body.get("status", existing["status"] or "pending")
                    if new_status not in ("pending", "registered"):
                        new_status = "pending"
                    rebuilt = build_result_payload(
                        sayyad_id=incoming_sayyad,
                        serial=body.get("serial", existing["serial"]),
                        series=body.get("series", existing["series"]),
                        confidence=body.get("confidence", existing["confidence"] or "high"),
                        method=existing["method"],
                        raw_text=existing["raw_text"],
                        header_box=json.loads(existing["header_box_json"] or "null"),
                    )
                    conn.execute(
                        """
                        UPDATE checks
                        SET sayad_id = ?, serial = ?, series = ?, confidence = ?, status = ?, validations_json = ?
                        WHERE id = ?
                        """,
                        (
                            rebuilt["sayyad_id"],
                            rebuilt["serial"],
                            rebuilt["series"],
                            rebuilt["confidence"],
                            new_status,
                            json.dumps(rebuilt["validations"], ensure_ascii=False),
                            check_id,
                        ),
                    )
                    conn.commit()
                    updated = conn.execute(
                        f"SELECT {SELECT_CHECK_COLS} FROM checks WHERE id = ?",
                        (check_id,),
                    ).fetchone()
                finally:
                    conn.close()
            self._send_json(HTTPStatus.OK, {"item": row_to_dict(updated)})
        except Exception as exc:  # noqa: BLE001
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        m = re.fullmatch(r"/api/checks/([a-f0-9]+)", parsed.path)
        if not m:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "رکورد یافت نشد"})
            return
        check_id = m.group(1)
        with _DB_LOCK:
            conn = get_conn()
            try:
                existing = conn.execute(
                    "SELECT id FROM checks WHERE id = ?",
                    (check_id,),
                ).fetchone()
                if not existing:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "چک مورد نظر یافت نشد"})
                    return
                conn.execute("DELETE FROM checks WHERE id = ?", (check_id,))
                conn.commit()
            finally:
                conn.close()
        if UPLOADS_DIR.exists():
            for p in UPLOADS_DIR.glob(f"{check_id}*"):
                p.unlink(missing_ok=True)
        self._send_json(HTTPStatus.OK, {"ok": True})


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def run_server(host: str = "127.0.0.1", port: int = 8765) -> None:
    init_db()
    start_worker_warmup()
    server_instance = None
    bound_port = port
    for candidate_port in range(port, port + 10):
        try:
            server_instance = ReusableThreadingHTTPServer((host, candidate_port), SayadHandler)
            bound_port = candidate_port
            break
        except OSError:
            continue
    if server_instance is None:
        raise RuntimeError(f"هیچ پورت آزادی در بازه {port} تا {port + 9} پیدا نشد.")

    print(f"Sayad Check Extractor running at http://{host}:{bound_port}", flush=True)
    try:
        server_instance.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server_instance.server_close()


if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8765"))
    run_server(host=host, port=port)
