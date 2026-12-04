"""Sayad Check (چک صیادی) extraction engine.

Extracts 3 core fields from Iranian Sayad bank cheques:
1. sayyad_id (شناسه صیادی ۱۶ رقمی)
2. serial    (شماره سریال چک)
3. series    (سری چک)
4. confidence ("high" | "medium" | "low")

Supports two extraction modes:
1. Local offline extraction using macOS Vision OCR (`ocr_helper`) + QR/barcode
   detection + spatial Sayad parser (zero API key needed).
2. Optional AI Vision extraction via Gemini or OpenAI-compatible Vision APIs
   (using Python standard library `urllib.request`, zero external dependencies).
"""

from __future__ import annotations

import atexit
import base64
import json
import os
import re
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
OCR_HELPER_PATH = BASE_DIR / "ocr_helper"
ENV_FILE_PATH = BASE_DIR / ".env"


def load_env_key(var_name: str) -> str:
    """Read an API key from process env or local `.env` file if present."""
    val = os.environ.get(var_name, "").strip()
    if val:
        return val
    if ENV_FILE_PATH.is_file():
        for line in ENV_FILE_PATH.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            k, v = stripped.split("=", 1)
            if k.strip() == var_name:
                return v.strip().strip('"').strip("'")
    return ""

DIGIT_TRANSLATION = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩０１２３４５６７８９",
    "012345678901234567890123456789",
)

PERSIAN_CHAR_TRANSLATION = str.maketrans(
    {
        "ي": "ی",
        "ى": "ی",
        "ك": "ک",
        "ة": "ه",
        "ۀ": "ه",
        "أ": "ا",
        "إ": "ا",
        "ؤ": "و",
        "ـ": "",
    }
)


def normalize_digits(text: str) -> str:
    """Convert Persian, Arabic-Indic, and fullwidth digits to ASCII digits."""
    if not text:
        return ""
    return text.translate(DIGIT_TRANSLATION)


def normalize_persian(text: str) -> str:
    """Normalize Arabic/Persian character variants, digits, and control chars."""
    if not text:
        return ""
    cleaned = text.replace("\u200c", " ").replace("\u200f", "").replace("\u200e", "")
    cleaned = cleaned.translate(PERSIAN_CHAR_TRANSLATION)
    cleaned = normalize_digits(cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _box_center(box: dict[str, float]) -> tuple[float, float]:
    return (
        box.get("x", 0.0) + box.get("w", 0.0) / 2.0,
        box.get("y", 0.0) + box.get("h", 0.0) / 2.0,
    )


def _find_spatial_neighbors(
    lines: list[dict[str, Any]],
    anchor: dict[str, Any],
    max_dx: float = 0.45,
    max_dy: float = 0.08,
) -> list[dict[str, Any]]:
    """Return lines spatially near an anchor label (same row left/right or directly below)."""
    abox = anchor.get("box") or {}
    ax, ay = _box_center(abox)
    ah = max(abox.get("h", 0.03), 0.02)
    neighbors: list[tuple[float, dict[str, Any]]] = []

    for item in lines:
        if item is anchor:
            continue
        ibox = item.get("box") or {}
        ix, iy = _box_center(ibox)
        dx = abs(ix - ax)
        dy = iy - ay
        same_row = abs(dy) <= max(ah * 1.35, 0.035) and dx <= max_dx
        directly_below = 0 < dy <= max(ah * 2.8, max_dy) and abs(ix - ax) <= 0.25
        if same_row or directly_below:
            dist = (dx * 0.6) + (abs(dy) * 2.0)
            neighbors.append((dist, item))

    neighbors.sort(key=lambda pair: pair[0])
    return [pair[1] for pair in neighbors]


def _extract_sayad_id(
    lines: list[dict[str, Any]],
    barcodes: list[dict[str, Any]],
) -> tuple[str, str, dict[str, float] | None]:
    """Extract the 16-digit Sayad ID (شناسه صیادی) and its bounding box."""
    barcode_sayad = ""
    for bc in barcodes:
        payload = normalize_digits(bc.get("payload", ""))
        m = re.search(r"(?<!\d)(\d{16})(?!\d)", payload)
        if m:
            barcode_sayad = m.group(1)
            break

    candidates: list[tuple[int, str, dict[str, float] | None]] = []
    for line in lines:
        norm = normalize_persian(line.get("text", ""))
        box = line.get("box") or {}
        has_kw = any(k in norm.lower() for k in ("صیاد", "شناسه", "sayad"))

        for m in re.finditer(r"(?<!\d)(\d(?:[\s\-._]*\d){15})(?!\d)", norm):
            digits = re.sub(r"\D", "", m.group(1))
            if len(digits) == 16:
                score = 40
                if has_kw:
                    score += 50
                if box.get("y", 0.5) < 0.45:
                    score += 15
                if box.get("x", 0.0) >= 0.25:
                    score += 10
                if "کارت" in norm or "شبا" in norm:
                    score -= 30
                candidates.append((score, digits, box))

        if has_kw:
            for nb in _find_spatial_neighbors(lines, line, max_dx=0.55, max_dy=0.10):
                nb_norm = normalize_persian(nb.get("text", ""))
                nb_box = nb.get("box") or {}
                for m in re.finditer(r"(?<!\d)(\d(?:[\s\-._]*\d){15})(?!\d)", nb_norm):
                    digits = re.sub(r"\D", "", m.group(1))
                    if len(digits) == 16:
                        candidates.append((95, digits, nb_box))

    best_box: dict[str, float] | None = None
    if candidates:
        candidates.sort(key=lambda c: c[0], reverse=True)
        best_box = candidates[0][2]
        if barcode_sayad:
            for _, d, b in candidates:
                if d == barcode_sayad:
                    best_box = b
                    break
            return barcode_sayad, "barcode", best_box
        return candidates[0][1], "ocr", best_box

    if barcode_sayad:
        return barcode_sayad, "barcode", None

    # Combine adjacent OCR boxes on the same horizontal row (catches grouped 16-digit Sayad IDs)
    for line in lines:
        box = line.get("box") or {}
        if box.get("y", 0.5) > 0.55:
            continue
        row = _same_row_lines(lines, line)
        if len(row) < 2:
            continue
        row_text = normalize_persian(" ".join(ln.get("text", "") for ln in row))
        for m in re.finditer(r"(?<!\d)(\d(?:[\s\-._]*\d){15})(?!\d)", row_text):
            digits = re.sub(r"\D", "", m.group(1))
            if len(digits) == 16:
                return digits, "ocr", box

    joined = normalize_digits(" ".join(l.get("text", "") for l in lines))
    for m in re.finditer(r"(?<!\d)(\d(?:[\s\-]*\d){15})(?!\d)", joined):
        digits = re.sub(r"\D", "", m.group(1))
        if len(digits) == 16:
            return digits, "ocr", None

    return "", "", None


def _is_directly_above_sayad(
    box: dict[str, float],
    sayad_box: dict[str, float] | None,
) -> bool:
    """True when `box` is positioned directly above the Sayad 16-digit ID box."""
    if not box or not sayad_box:
        return False
    bx, by = _box_center(box)
    sx, sy = _box_center(sayad_box)
    dy = sy - by
    return 0.01 <= dy <= 0.14 and abs(bx - sx) <= 0.18


def _same_row_lines(lines: list[dict[str, Any]], target_line: dict[str, Any]) -> list[dict[str, Any]]:
    """Return lines on roughly the same horizontal row, sorted left-to-right with overlapping duplicates removed."""
    tbox = target_line.get("box") or {}
    _, ty = _box_center(tbox)
    th = max(tbox.get("h", 0.03), 0.02)
    row = [
        ln
        for ln in lines
        if abs(_box_center(ln.get("box") or {})[1] - ty) <= max(th * 1.1, 0.03)
    ]
    # Prefer wider / longer detections first when deduplicating overlapping ROI vs full-image boxes
    row.sort(key=lambda ln: ((ln.get("box") or {}).get("w", 0.0), len(ln.get("text", ""))), reverse=True)
    deduped: list[dict[str, Any]] = []
    for ln in row:
        b = ln.get("box") or {}
        x0 = b.get("x", 0.0)
        x1 = x0 + b.get("w", 0.0)
        bw = max(x1 - x0, 1e-6)
        overlaps = False
        for kept in deduped:
            kb = kept.get("box") or {}
            kx0 = kb.get("x", 0.0)
            kx1 = kx0 + kb.get("w", 0.0)
            ov = min(x1, kx1) - max(x0, kx0)
            if ov > 0.45 * min(bw, max(kx1 - kx0, 1e-6)):
                overlaps = True
                break
        if not overlaps:
            deduped.append(ln)
    deduped.sort(key=lambda ln: (ln.get("box") or {}).get("x", 0.0))
    return deduped


def _extract_series_and_serial(
    lines: list[dict[str, Any]],
    sayad_id: str,
    sayad_box: dict[str, float] | None = None,
) -> tuple[str, str]:
    """Extract check series (سری) and check serial (سریال)."""
    pair_candidates: list[tuple[int, str, str]] = []
    serial_candidates: list[tuple[int, str, dict[str, Any]]] = []

    def is_excluded(num: str) -> bool:
        if not num:
            return True
        if num == sayad_id or len(num) == 16:
            return True
        return False

    combined_patterns = [
        ("series_first", 40, re.compile(r"(?<!\d)(\d{2,5})\s*[/\\|]\s*(\d{5,8})(?!\d)")),
        ("serial_first", 25, re.compile(r"(?<!\d)(\d{5,8})\s*[/\\|]\s*(\d{2,5})(?!\d)")),
    ]

    for line in lines:
        norm = normalize_persian(line.get("text", ""))
        box = line.get("box") or {}
        x = box.get("x", 0.5)
        y = box.get("y", 0.5)

        has_serial_kw = bool(re.search(r"(?:شماره\s*)?سریال|serial|شماره\s*چک", norm, re.I))
        has_series_kw = bool(re.search(r"سری(?!ال)", norm))
        above_sayad = _is_directly_above_sayad(box, sayad_box)

        if re.search(r"(?<!\d)1[34]\d{2}\s*[/\-]\s*\d{1,2}\s*[/\-]\s*\d{1,2}(?!\d)", norm):
            continue

        for order, pat_bonus, pat in combined_patterns:
            for m in pat.finditer(norm):
                left, right = m.group(1), m.group(2)
                ser_part, serl_part = (left, right) if order == "series_first" else (right, left)
                if is_excluded(serl_part):
                    continue
                score = 60 + pat_bonus
                if above_sayad:
                    score += 80
                if y < 0.35:
                    score += 25
                if x >= 0.25:
                    score += 15
                if has_serial_kw or has_series_kw:
                    score += 15
                pair_candidates.append((score, ser_part, serl_part))

        if above_sayad or y < 0.35:
            for m in re.finditer(r"(?<!\d)(\d{4})\s+(\d{5,8})(?!\d)", norm):
                ser_part, serl_part = m.group(1), m.group(2)
                if not is_excluded(serl_part):
                    score = 75 + (70 if above_sayad else 0) + (15 if x >= 0.25 else 0)
                    pair_candidates.append((score, ser_part, serl_part))

        for m in re.finditer(r"(?<!\d)(\d{5,10})(?!\d)", norm):
            num = m.group(1)
            if is_excluded(num):
                continue
            score = 15
            if has_serial_kw:
                score += 65
            if above_sayad:
                score += 65
            if len(num) in (6, 7, 8):
                score += 15
            if y < 0.35:
                score += 20
            elif y > 0.78:
                score += 5
            if x >= 0.25:
                score += 10
            serial_candidates.append((score, num, line))

        if has_serial_kw:
            for nb in _find_spatial_neighbors(lines, line, max_dx=0.40, max_dy=0.08):
                nb_norm = normalize_persian(nb.get("text", ""))
                for m in re.finditer(r"(?<!\d)(\d{5,10})(?!\d)", nb_norm):
                    num = m.group(1)
                    if not is_excluded(num):
                        serial_candidates.append(
                            (85 + (5 if len(num) in (6, 7, 8) else 0), num, nb)
                        )

    for score, serl_num, serl_line in serial_candidates:
        row_lines = _same_row_lines(lines, serl_line)
        if len(row_lines) < 2:
            continue
        row_text = " ".join(normalize_persian(ln.get("text", "")) for ln in row_lines)
        for m in re.finditer(rf"(?<!\d)(\d{{4}})\s*[/\\|]?\s*{re.escape(serl_num)}(?!\d)", row_text):
            ser_part = m.group(1)
            bonus = 55 if "/" in m.group(0) or "\\" in m.group(0) or "|" in m.group(0) else 25
            pair_candidates.append((score + bonus, ser_part, serl_num))

    if pair_candidates:
        pair_candidates.sort(key=lambda c: c[0], reverse=True)
        _, best_series, best_serial = pair_candidates[0]
        return best_series, best_serial

    best_serial = ""
    best_serial_line: dict[str, Any] | None = None
    if serial_candidates:
        serial_candidates.sort(key=lambda c: c[0], reverse=True)
        best_serial = serial_candidates[0][1]
        best_serial_line = serial_candidates[0][2]

    series_candidates: list[tuple[int, str]] = []
    if best_serial_line is not None:
        for nb in _find_spatial_neighbors(lines, best_serial_line, max_dx=0.30, max_dy=0.05):
            nb_norm = normalize_persian(nb.get("text", ""))
            for m in re.finditer(r"(?<!\d)(\d{4})(?!\d)", nb_norm):
                val = m.group(1)
                if not (1350 <= int(val) <= 1450):
                    s = 70 + (20 if "/" in nb_norm else 0)
                    series_candidates.append((s, val))

    for line in lines:
        norm = normalize_persian(line.get("text", ""))
        box = line.get("box") or {}
        has_series_kw = bool(re.search(r"سری(?!ال)", norm))
        above_sayad = _is_directly_above_sayad(box, sayad_box)
        if has_series_kw or above_sayad:
            for m in re.finditer(r"(?<!\d)(\d{4})(?!\d)", norm):
                val = m.group(1)
                if not (1350 <= int(val) <= 1450):
                    s = 40 + (45 if above_sayad else 0) + (35 if has_series_kw else 0) + (15 if "/" in norm else 0)
                    series_candidates.append((s, val))

    best_series = ""
    if series_candidates:
        series_candidates.sort(key=lambda c: c[0], reverse=True)
        best_series = series_candidates[0][1]

    return best_series, best_serial


def _infer_header_box(
    ocr_data: dict[str, Any],
    sayad_box: dict[str, float] | None,
) -> dict[str, float] | None:
    """Return normalized top-header region `{x, y, w, h}` containing the 3 check numbers."""
    hb = ocr_data.get("header_box")
    if isinstance(hb, dict) and hb.get("w", 0) > 0 and hb.get("h", 0) > 0:
        return {
            "x": float(hb["x"]),
            "y": float(hb["y"]),
            "w": float(hb["w"]),
            "h": float(hb["h"]),
        }
    if sayad_box:
        sx = float(sayad_box.get("x", 0.1))
        sy = float(sayad_box.get("y", 0.15))
        sw = float(sayad_box.get("w", 0.2))
        sh = float(sayad_box.get("h", 0.05))
        x0 = max(0.0, sx - sw * 0.6)
        y0 = max(0.0, sy - sh * 3.0)
        x1 = min(1.0, sx + sw * 1.4)
        y1 = min(1.0, sy + sh * 1.8)
        return {"x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0}
    return None


def parse_ocr_output(ocr_data: dict[str, Any]) -> dict[str, Any]:
    """Parse OCR lines & barcodes into structured Sayad check fields."""
    lines: list[dict[str, Any]] = ocr_data.get("lines") or []
    barcodes: list[dict[str, Any]] = ocr_data.get("barcodes") or []

    qr_sayad = re.sub(r"\D", "", normalize_digits(str(ocr_data.get("qr_sayad") or "")))
    qr_serial = re.sub(r"\D", "", normalize_digits(str(ocr_data.get("qr_serial") or "")))
    roi_series = normalize_persian(str(ocr_data.get("roi_series") or "")).strip("-/")
    stub_ss = normalize_persian(str(ocr_data.get("stub_series_serial") or "")).strip()

    sayad_id, sayad_source, sayad_box = _extract_sayad_id(lines, barcodes)
    qr_matched_sayad = False
    if re.fullmatch(r"\d{16}", qr_sayad):
        sayad_id = qr_sayad
        sayad_source = "qr"
        qr_matched_sayad = True

    series_val, serial_val = _extract_series_and_serial(lines, sayad_id, sayad_box=sayad_box)
    if stub_ss:
        m_stub = re.search(r"(?<!\d)(\d{2,5})\s*[/\\|]\s*(\d{5,8})(?!\d)", stub_ss)
        if m_stub:
            series_val = m_stub.group(1)
            serial_val = m_stub.group(2)

    qr_matched_serial = False
    if re.fullmatch(r"\d{5,8}", qr_serial):
        serial_val = qr_serial
        qr_matched_serial = True
    if re.fullmatch(r"\d{2,5}(?:[-/]\d{2,4})?", roi_series):
        series_val = roi_series
    elif re.fullmatch(r"\d{2}-\d{5}", roi_series):
        # Trim 1 stray trailing stroke next to serial in XX-XXXX format (e.g. 14-14604 -> 14-1460)
        series_val = roi_series[:-1]

    # Determine local confidence level
    sayad_ok = bool(re.fullmatch(r"\d{16}", sayad_id))
    serial_ok = bool(re.fullmatch(r"\d{5,10}", serial_val))
    series_ok = bool(re.fullmatch(r"\d{2,5}(?:[-/]\d{2,4})?", series_val))

    if sayad_ok and serial_ok and series_ok and (qr_matched_sayad and qr_matched_serial):
        confidence = "high"
    elif sayad_ok and serial_ok and series_ok:
        confidence = "medium"
    else:
        confidence = "low"

    raw_text = "\n".join(l.get("text", "") for l in lines if l.get("text"))
    method = "local_vision+qr" if sayad_source in ("barcode", "qr") else "local_vision"
    return build_result_payload(
        sayyad_id=sayad_id,
        serial=serial_val,
        series=series_val,
        confidence=confidence,
        method=method,
        raw_text=raw_text,
        header_box=_infer_header_box(ocr_data, sayad_box),
    )


def _normalize_series_value(raw: str) -> str:
    """Normalize series value, converting digits and stripping extra spaces/hyphens."""
    cleaned = normalize_persian(raw or "")
    cleaned = re.sub(r"\s+", "", cleaned)
    # Keep internal separator (e.g. 14-1460 or 12/34) while stripping leading/trailing dashes/slashes
    cleaned = cleaned.strip("-/")
    return cleaned


def build_result_payload(
    *,
    sayyad_id: str = "",
    serial: str = "",
    series: str = "",
    confidence: str = "medium",
    method: str = "local_vision",
    raw_text: str = "",
    header_box: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Normalize extracted fields and compute validation flags."""
    sayyad_clean = re.sub(r"\D", "", normalize_digits(sayyad_id or ""))
    serial_clean = re.sub(r"\D", "", normalize_digits(serial or ""))
    series_clean = _normalize_series_value(series or "")

    sayyad_valid = bool(re.fullmatch(r"\d{16}", sayyad_clean))
    serial_valid = bool(re.fullmatch(r"\d{5,10}", serial_clean))
    series_valid = bool(
        re.fullmatch(r"(?:\d{2,5}(?:[-/]\d{2,4})?|[آ-ی]{1,3}[-/]?\d{1,4}|\d{1,4}[-/]?[آ-ی]{1,3})", series_clean)
    )

    conf_clean = str(confidence or "").strip().lower()
    if conf_clean not in ("high", "medium", "low"):
        conf_clean = "high" if (sayyad_valid and serial_valid and series_valid) else "low"

    # Downgrade confidence automatically if strict validation fails
    if not (sayyad_valid and serial_valid and series_valid):
        conf_clean = "low"

    validations = {
        "sayyad_id_valid": sayyad_valid,
        "serial_valid": serial_valid,
        "series_valid": series_valid,
    }

    return {
        "sayyad_id": sayyad_clean,
        "serial": serial_clean,
        "series": series_clean,
        "confidence": conf_clean,
        "validations": validations,
        "method": method,
        "raw_text": raw_text,
        "header_box": header_box,
    }


_WORKER_LOCK = threading.Lock()
_WORKER_PROC: subprocess.Popen[str] | None = None


def _close_worker() -> None:
    global _WORKER_PROC
    if _WORKER_PROC is not None:
        try:
            _WORKER_PROC.terminate()
            _WORKER_PROC.wait(timeout=2)
        except Exception:  # noqa: BLE001
            try:
                _WORKER_PROC.kill()
            except Exception:  # noqa: BLE001
                pass
        _WORKER_PROC = None


atexit.register(_close_worker)


def _ensure_worker() -> subprocess.Popen[str]:
    global _WORKER_PROC
    if _WORKER_PROC is not None and _WORKER_PROC.poll() is None:
        return _WORKER_PROC
    proc = subprocess.Popen(
        [str(OCR_HELPER_PATH), "--worker"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    ready_line = proc.stdout.readline().strip()
    if not ready_line:
        proc.kill()
        raise RuntimeError("خطا در راه‌اندازی موتور OCR بومی")
    _WORKER_PROC = proc
    return proc


def start_worker_warmup() -> None:
    """Start persistent `ocr_helper --worker` in background so Vision text models warm up early."""
    if not OCR_HELPER_PATH.exists():
        return

    def _warm() -> None:
        with _WORKER_LOCK:
            try:
                _ensure_worker()
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=_warm, daemon=True).start()


def run_local_ocr(image_path: str | Path) -> dict[str, Any]:
    """Run compiled macOS Vision `ocr_helper` on an image file (via persistent worker)."""
    if not OCR_HELPER_PATH.exists():
        raise RuntimeError(
            "فایل اجرایی OCR بومی (ocr_helper) یافت نشد. لطفاً دستور کامپایل را اجرا کنید."
        )
    abs_path = str(Path(image_path).resolve())
    with _WORKER_LOCK:
        for attempt in range(2):
            try:
                proc = _ensure_worker()
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(abs_path + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline().strip()
                if not line:
                    raise EOFError("ocr_helper worker closed stdout")
                data = json.loads(line)
                if not data.get("ok"):
                    raise RuntimeError(f"خطای Vision: {data.get('error', 'unknown')}")
                return data
            except (BrokenPipeError, EOFError, OSError):
                _close_worker()
                if attempt == 1:
                    break

    # Fallback one-shot execution
    proc_one = subprocess.run(
        [str(OCR_HELPER_PATH), abs_path],
        capture_output=True,
        text=True,
        timeout=90,
    )
    stdout = (proc_one.stdout or "").strip()
    if proc_one.returncode != 0:
        err_msg = (proc_one.stderr or "").strip()
        if stdout:
            try:
                parsed = json.loads(stdout)
                err_msg = parsed.get("error", err_msg)
            except json.JSONDecodeError:
                pass
        raise RuntimeError(f"خطای موتور OCR بومی: {err_msg or f'exit {proc_one.returncode}'}")

    data = json.loads(stdout)
    if not data.get("ok"):
        raise RuntimeError(f"خطای Vision: {data.get('error', 'unknown')}")
    return data


AI_EXTRACTION_PROMPT = """You are a strict, high-precision OCR extractor for Iranian Sayad Bank Cheques (چک صیادی) AND Cheque Stubs (ته‌برگ / ته چک).
Extract ONLY these 3 fields from the cheque or cheque stub image following these strict rules:
1. "sayyad_id": Exactly a 16-digit number (at the top-left of the cheque next to «شناسه صیادی», or on a cheque stub printed below the series/serial line often in 4 groups of 4 digits like `8842 0500 3915 1372`).
2. "serial": Usually a 6-digit number (next to «سریال» or «شماره سریال», or after `/` in `<series>/<serial>` on both cheques and cheque stubs).
3. "series": A shorter number (usually 2 to 5 digits, or combined with `/` or `-` or a letter like `12/34`, `14-1460`, or `99266` before `/`) located right next to or above the serial. Do NOT swap `series` and `serial`.
4. Convert ALL Persian and Arabic digits (۰-۹, ٠-٩) to standard English ASCII digits (0-9). Remove all spaces and remove any extra dashes/hyphens in `sayyad_id` and `serial` (only keep structural `/` or `-` inside `series` if printed like `12/34` or `14-1460`).
5. Set "confidence" to "high", "medium", or "low" based on image clarity and certainty (use "low" if any digit is blurry, cut off, or `sayyad_id` is not 16 digits).

Return ONLY raw JSON in this exact format without markdown fences:
{
  "sayyad_id": "string (16 digits)",
  "serial": "string",
  "series": "string",
  "confidence": "high | medium | low"
}"""


def _parse_json_from_llm(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    m = re.search(r"\{.*\}", cleaned, re.S)
    if m:
        cleaned = m.group(0)
    return json.loads(cleaned)


def preprocess_image_for_vision(
    image_path: str | Path,
    image_bytes: bytes,
    mime_type: str = "image/jpeg",
) -> tuple[bytes, str, bool]:
    """Lightweight preprocessing before Vision LLM: EXIF rotation fix + mild contrast boost.

    Returns (processed_bytes, processed_mime_type, preprocessed_flag).
    Falls back cleanly to original bytes if `ocr_helper` is unavailable or fails.
    """
    if not OCR_HELPER_PATH.exists() or not image_path:
        return image_bytes, mime_type, False

    src_path = Path(image_path)
    if not src_path.is_file():
        return image_bytes, mime_type, False

    tmp_fd, tmp_name = tempfile.mkstemp(suffix=".jpg", prefix="sayad_prep_")
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    try:
        proc = subprocess.run(
            [str(OCR_HELPER_PATH), "--preprocess", str(src_path), str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if proc.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
            return tmp_path.read_bytes(), "image/jpeg", True
    except Exception:  # noqa: BLE001
        pass
    finally:
        tmp_path.unlink(missing_ok=True)

    return image_bytes, mime_type, False


GEMINI_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "sayyad_id": {"type": "STRING", "description": "16-digit Sayad ID in ASCII digits"},
        "serial": {"type": "STRING", "description": "Cheque serial number in ASCII digits"},
        "series": {"type": "STRING", "description": "Cheque series in ASCII digits/letters"},
        "confidence": {"type": "STRING", "enum": ["high", "medium", "low"]},
    },
    "required": ["sayyad_id", "serial", "series", "confidence"],
}


def extract_with_gemini(
    image_bytes: bytes,
    mime_type: str,
    api_key: str,
    model: str = "gemini-2.5-flash",
    preprocessed: bool = False,
) -> dict[str, Any]:
    """Extract Sayad check fields using Gemini Vision REST API with structured JSON schema."""
    model_name = (model or "gemini-2.5-flash").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key.strip()}"
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": AI_EXTRACTION_PROMPT},
                    {
                        "inline_data": {
                            "mime_type": mime_type or "image/jpeg",
                            "data": base64.b64encode(image_bytes).decode("ascii"),
                        }
                    },
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "responseSchema": GEMINI_RESPONSE_SCHEMA,
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"خطای API جمنای ({exc.code}): {detail[:300]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"عدم دسترسی به سرور جمنای: {exc.reason}") from exc

    text = body["candidates"][0]["content"]["parts"][0]["text"]
    parsed = _parse_json_from_llm(text)
    suffix = "+prep" if preprocessed else ""
    return build_result_payload(
        sayyad_id=str(parsed.get("sayyad_id", parsed.get("sayad_id", ""))),
        serial=str(parsed.get("serial", "")),
        series=str(parsed.get("series", "")),
        confidence=str(parsed.get("confidence", "medium")),
        method=f"gemini:{model_name}{suffix}",
        raw_text=text,
    )


def extract_with_openai(
    image_bytes: bytes,
    mime_type: str,
    api_key: str,
    model: str = "gpt-4o-mini",
    base_url: str = "https://api.openai.com/v1",
    preprocessed: bool = False,
) -> dict[str, Any]:
    """Extract Sayad check fields using OpenAI-compatible Vision REST API."""
    endpoint = base_url.rstrip("/") + "/chat/completions"
    b64 = base64.b64encode(image_bytes).decode("ascii")
    data_uri = f"data:{mime_type or 'image/jpeg'};base64,{b64}"
    model_name = (model or "gpt-4o-mini").strip()

    payload = {
        "model": model_name,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": AI_EXTRACTION_PROMPT},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            }
        ],
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key.strip()}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"خطای API هوش مصنوعی ({exc.code}): {detail[:300]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"عدم دسترسی به سرور هوش مصنوعی: {exc.reason}") from exc

    text = body["choices"][0]["message"]["content"]
    parsed = _parse_json_from_llm(text)
    suffix = "+prep" if preprocessed else ""
    return build_result_payload(
        sayyad_id=str(parsed.get("sayyad_id", parsed.get("sayad_id", ""))),
        serial=str(parsed.get("serial", "")),
        series=str(parsed.get("series", "")),
        confidence=str(parsed.get("confidence", "medium")),
        method=f"openai:{model_name}{suffix}",
        raw_text=text,
    )


def extract_check(
    image_path: str | Path,
    image_bytes: bytes,
    mime_type: str = "image/jpeg",
    mode: str = "ai",
    provider: str = "gemini",
    api_key: str = "",
    model: str = "",
    base_url: str = "",
) -> dict[str, Any]:
    """Extract Sayad check fields according to requested mode."""
    effective_key = (api_key or "").strip()
    if not effective_key and provider == "gemini":
        effective_key = load_env_key("GEMINI_API_KEY")
    elif not effective_key and provider == "openai":
        effective_key = load_env_key("OPENAI_API_KEY")

    use_ai = mode == "ai" or (mode == "auto" and bool(effective_key))
    if use_ai:
        if not effective_key:
            raise ValueError("برای استفاده از مدل Vision LLM، کلید API را وارد کنید یا حالت آفلاین را انتخاب کنید.")
        prep_bytes, prep_mime, preprocessed = preprocess_image_for_vision(
            image_path, image_bytes, mime_type
        )
        if provider == "openai":
            return extract_with_openai(
                prep_bytes,
                prep_mime,
                effective_key,
                model=model or "gpt-4o-mini",
                base_url=base_url or "https://api.openai.com/v1",
                preprocessed=preprocessed,
            )
        return extract_with_gemini(
            prep_bytes,
            prep_mime,
            effective_key,
            model=model or "gemini-2.5-flash",
            preprocessed=preprocessed,
        )

    ocr_data = run_local_ocr(image_path)
    return parse_ocr_output(ocr_data)
