"""Unit and integration tests for Sayad Check Extractor."""

from __future__ import annotations

import base64
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import sayad_parser  # noqa: E402
import server  # noqa: E402


class SayadParserTests(unittest.TestCase):
    def test_digit_and_persian_normalization(self) -> None:
        raw = "شناسه صيادي: ۱۲۳۴ ۵۶۷۸ ۹۰۱۲ ۳۴۵۶"
        norm = sayad_parser.normalize_persian(raw)
        self.assertIn("شناسه صیادی", norm)
        self.assertIn("1234 5678 9012 3456", norm)

    def test_standard_sayad_combined_4digit_series_slash_serial(self) -> None:
        """4-digit series before slash + serial directly above 16-digit Sayad ID."""
        ocr_data = {
            "ok": True,
            "barcodes": [],
            "lines": [
                {"text": "۳۳۸۶/ ۱۲۳۴۵۶", "box": {"x": 0.08, "y": 0.15, "w": 0.11, "h": 0.04}},
                {"text": "۱۲۳۴۵۶۱۲۳۴۵۶۰۰۳۴", "box": {"x": 0.07, "y": 0.21, "w": 0.13, "h": 0.03}},
                {"text": "۳۳۸۶/۱۲۳۴۵۶", "box": {"x": 0.37, "y": 0.15, "w": 0.11, "h": 0.04}},
                {"text": "۱۲۳۴۵۶۱۲۳۴۵۶۰۰۳۴", "box": {"x": 0.36, "y": 0.21, "w": 0.13, "h": 0.03}},
            ],
        }
        result = sayad_parser.parse_ocr_output(ocr_data)
        self.assertEqual(result["sayyad_id"], "1234561234560034")
        self.assertEqual(result["series"], "3386")
        self.assertEqual(result["serial"], "123456")
        self.assertEqual(result["confidence"], "medium")
        self.assertIsNotNone(result["header_box"])
        self.assertTrue(all(result["validations"].values()))

    def test_invalid_sayyad_forces_low_confidence(self) -> None:
        payload = sayad_parser.build_result_payload(
            sayyad_id="12345",
            serial="751472",
            series="14-1460",
            confidence="high",
        )
        self.assertFalse(payload["validations"]["sayyad_id_valid"])
        self.assertEqual(payload["confidence"], "low")

    def test_qr_guided_roi_series_with_hyphen_format(self) -> None:
        ocr_data = {
            "ok": True,
            "barcodes": [{"payload": "01\n1\n4680234271\nIR740170000000119341969006\n17_03318\n751472\n7312050008808063"}],
            "qr_sayad": "7312050008808063",
            "qr_serial": "751472",
            "roi_series": "14-1460",
            "header_box": {"x": 0.08, "y": 0.21, "w": 0.32, "h": 0.19},
            "lines": [],
        }
        result = sayad_parser.parse_ocr_output(ocr_data)
        self.assertEqual(result["sayyad_id"], "7312050008808063")
        self.assertEqual(result["serial"], "751472")
        self.assertEqual(result["series"], "14-1460")
        self.assertEqual(result["confidence"], "high")
        self.assertEqual(result["header_box"]["w"], 0.32)
        self.assertTrue(all(result["validations"].values()))

    def test_ai_prompt_contains_strict_schema_keys(self) -> None:
        for key in ('"sayyad_id"', '"serial"', '"series"', '"confidence"'):
            self.assertIn(key, sayad_parser.AI_EXTRACTION_PROMPT)

    def test_preprocess_image_for_vision_outputs_jpeg(self) -> None:
        png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAIAAAACUFjqAAAAEklEQVR4nGP8z4APMOGVHbHSAEEsAROxCnMTAAAAAElFTkSuQmCC"
        )
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tf.write(png_bytes)
            tmp_path = Path(tf.name)
        try:
            out_bytes, out_mime, prep_ok = sayad_parser.preprocess_image_for_vision(
                tmp_path, png_bytes, "image/png"
            )
            self.assertTrue(prep_ok)
            self.assertEqual(out_mime, "image/jpeg")
            self.assertTrue(out_bytes.startswith(b"\xff\xd8\xff"))
        finally:
            tmp_path.unlink(missing_ok=True)

    def test_extract_check_ai_runs_preprocessing_and_gemini_schema(self) -> None:
        png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAoAAAAKCAIAAAACUFjqAAAAEklEQVR4nGP8z4APMOGVHbHSAEEsAROxCnMTAAAAAElFTkSuQmCC"
        )
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tf.write(png_bytes)
            tmp_path = Path(tf.name)

        captured: dict[str, object] = {}

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self) -> bytes:
                return json.dumps(
                    {
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "text": json.dumps(
                                                {
                                                    "sayyad_id": "۷۳۱۲۰۵۰۰۰۸۸۰۸۰۶۳",
                                                    "serial": "۷۵۱۴۷۲",
                                                    "series": "۱۴-۱۴۶۰",
                                                    "confidence": "high",
                                                }
                                            )
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ).encode("utf-8")

        def fake_urlopen(req, timeout=45):  # noqa: ARG001
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp()

        try:
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                res = sayad_parser.extract_check(
                    image_path=tmp_path,
                    image_bytes=png_bytes,
                    mime_type="image/png",
                    mode="ai",
                    provider="gemini",
                    api_key="test-key",
                )
            gen_cfg = captured["body"]["generationConfig"]  # type: ignore[index]
            self.assertEqual(gen_cfg["responseMimeType"], "application/json")
            self.assertIn("responseSchema", gen_cfg)
            self.assertEqual(
                captured["body"]["contents"][0]["parts"][1]["inline_data"]["mime_type"],  # type: ignore[index]
                "image/jpeg",
            )
            self.assertEqual(res["sayyad_id"], "7312050008808063")
            self.assertEqual(res["serial"], "751472")
            self.assertEqual(res["series"], "14-1460")
            self.assertEqual(res["confidence"], "high")
            self.assertEqual(res["method"], "gemini:gemini-2.5-flash+prep")
        finally:
            tmp_path.unlink(missing_ok=True)

    def test_cheque_stub_grouped_sayad_and_5digit_series(self) -> None:
        """Cheque stubs (ته چک) with DataMatrix barcode, 4-group Sayad ID, and 5-digit series."""
        ocr_data = {
            "ok": True,
            "barcodes": [{"symbology": "VNBarcodeSymbologyDataMatrix", "payload": "SBP000000000001337112330"}],
            "qr_sayad": "",
            "qr_serial": "",
            "stub_series_serial": "99266/473681",
            "header_box": {"x": 0.27, "y": 0.36, "w": 0.43, "h": 0.16},
            "lines": [
                {"text": "8842", "box": {"x": 0.28, "y": 0.45, "w": 0.08, "h": 0.02}},
                {"text": "0500 3915 1372", "box": {"x": 0.38, "y": 0.45, "w": 0.30, "h": 0.025}},
                {"text": "0500", "box": {"x": 0.37, "y": 0.45, "w": 0.10, "h": 0.02}},
                {"text": "3915", "box": {"x": 0.48, "y": 0.45, "w": 0.09, "h": 0.02}},
            ],
        }
        res = sayad_parser.parse_ocr_output(ocr_data)
        self.assertEqual(res["sayyad_id"], "8842050039151372")
        self.assertEqual(res["series"], "99266")
        self.assertEqual(res["serial"], "473681")
        self.assertEqual(res["confidence"], "medium")
        self.assertTrue(all(res["validations"].values()))


class _DummySocket:
    """In-memory socket adapter for testing BaseHTTPRequestHandler without TCP ports."""

    def __init__(self, raw_request: bytes) -> None:
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):  # noqa: ANN002, ANN003, ANN201
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def close(self) -> None:
        pass


class ServerIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        tmp_path = Path(self.tmpdir.name)
        self.orig_data_dir = server.DATA_DIR
        self.orig_uploads_dir = server.UPLOADS_DIR
        self.orig_db_path = server.DB_PATH

        server.DATA_DIR = tmp_path / "data"
        server.UPLOADS_DIR = server.DATA_DIR / "uploads"
        server.DB_PATH = server.DATA_DIR / "checks.db"

        # Simulate legacy DB missing confidence/header_box_json/status
        server.ensure_dirs()
        conn = sqlite3.connect(server.DB_PATH)
        conn.execute(
            """
            CREATE TABLE checks (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                image_name TEXT NOT NULL,
                sayad_id TEXT NOT NULL DEFAULT '',
                serial TEXT NOT NULL DEFAULT '',
                series TEXT NOT NULL DEFAULT '',
                validations_json TEXT NOT NULL DEFAULT '{}',
                method TEXT NOT NULL DEFAULT '',
                raw_text TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()
        conn.close()
        server.init_db()

    def tearDown(self) -> None:
        server.DATA_DIR = self.orig_data_dir
        server.UPLOADS_DIR = self.orig_uploads_dir
        server.DB_PATH = self.orig_db_path
        self.tmpdir.cleanup()

    def _req(self, path: str, method: str = "GET", payload: dict | None = None) -> tuple[int, bytes]:
        body = json.dumps(payload).encode("utf-8") if payload is not None else b""
        headers = f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n"
        if payload is not None:
            headers += f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n"
        headers += "Connection: close\r\n\r\n"
        sock = _DummySocket(headers.encode("ascii") + body)
        server.SayadHandler(sock, ("127.0.0.1", 0), None)
        raw_resp = sock._wfile.getvalue()
        head, _, resp_body = raw_resp.partition(b"\r\n\r\n")
        status_line = head.split(b"\r\n", 1)[0].decode("ascii")
        status_code = int(status_line.split(" ", 2)[1])
        return status_code, resp_body

    def test_extract_patch_export_delete_and_security(self) -> None:
        status, health_raw = self._req("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(health_raw)["ok"])

        status_trav, _ = self._req("/static/../server.py")
        self.assertEqual(status_trav, 404)

        fake_ocr = {
            "ok": True,
            "barcodes": [],
            "qr_sayad": "1111222233334444",
            "qr_serial": "654321",
            "roi_series": "14-1460",
            "header_box": {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.2},
            "lines": [],
        }
        tiny_png = base64.b64encode(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        ).decode("ascii")

        with patch("sayad_parser.run_local_ocr", return_value=fake_ocr):
            status, body = self._req(
                "/api/extract",
                method="POST",
                payload={
                    "filename": "sample_check.png",
                    "mime_type": "image/png",
                    "data_base64": tiny_png,
                    "mode": "local",
                },
            )
        self.assertEqual(status, 200)
        item = json.loads(body)["item"]
        check_id = item["id"]
        self.assertEqual(item["sayyad_id"], "1111222233334444")
        self.assertEqual(item["serial"], "654321")
        self.assertEqual(item["series"], "14-1460")
        self.assertEqual(item["confidence"], "high")
        self.assertEqual(item["status"], "pending")

        status_img, _ = self._req(item["image_url"])
        self.assertEqual(status_img, 200)

        status, patched_raw = self._req(
            f"/api/checks/{check_id}",
            method="PATCH",
            payload={"series": "12/34", "status": "registered"},
        )
        self.assertEqual(status, 200)
        patched = json.loads(patched_raw)["item"]
        self.assertEqual(patched["series"], "12/34")
        self.assertEqual(patched["status"], "registered")

        status, csv_bytes = self._req("/api/export.csv")
        self.assertEqual(status, 200)
        csv_text = csv_bytes.decode("utf-8-sig")
        self.assertIn("شناسه صیادی", csv_text)
        self.assertIn("ثبت شده", csv_text)
        self.assertIn("1111222233334444", csv_text)

        status, json_bytes = self._req("/api/export.json")
        self.assertEqual(status, 200)
        exported = json.loads(json_bytes)
        self.assertEqual(exported[0]["sayyad_id"], "1111222233334444")

        status, _ = self._req(f"/api/checks/{check_id}", method="DELETE")
        self.assertEqual(status, 200)

        status, list_raw = self._req("/api/checks")
        self.assertEqual(json.loads(list_raw)["items"], [])


if __name__ == "__main__":
    unittest.main()
