#!/usr/bin/env python3
"""
Sortyx 2.0 — Cloud Run classification probe.

Sends every image in a directory to the Cloud Run classification endpoint and
prints, per image:
  - send time (when the request left this machine)
  - receive time (when the response arrived)
  - response time (round-trip latency)
  - classification output (label, item, confidence, category)
  - any errors (HTTP errors, timeouts, malformed responses)

Images are fetched from the web into ./probe_images/ on first run, or you can
point --dir at your own folder of JPEG/PNG files.

Usage:
  python3 scripts/probe_classification.py                       # download samples + probe
  python3 scripts/probe_classification.py --dir my_images       # probe an existing folder
  python3 scripts/probe_classification.py --no-download         # only probe, skip fetching
  python3 scripts/probe_classification.py --endpoint <URL> --timeout 60
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

import requests

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEFAULT_ENDPOINT = (
    "https://sortyx-classify-5bwsw4lr6q-el.a.run.app/api/three-mgrn-classify"
)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

# Sample images fetched from free/public image services covering a range of
# waste types (recyclable, glass/metal, non-recyclable, organic, e-waste).
SAMPLE_IMAGES = {
    # recyclable - plastic bottle (Coca-Cola PET product shot)
    "plastic_bottle.jpg": "https://images.openfoodfacts.org/images/products/5449000000996/1.jpg",
    # organic - bananas (bulk produce photo)
    "banana_peel.jpg": "https://images.openfoodfacts.org/images/products/4011/1.jpg",
    # glass jar (product shot)
    "glass_jar.jpg": "https://images.openfoodfacts.org/images/products/3017620422003/1.jpg",
    # canned drink (metal)
    "soda_can.jpg": "https://images.openfoodfacts.org/images/products/5449000131805/1.jpg",
    # generic scene (mixed/cluttered stress test)
    "mixed_waste.jpg": "https://picsum.photos/id/292/640/480.jpg",
    # generic scene 2
    "random_scene.jpg": "https://picsum.photos/id/431/640/480.jpg",
    # generic scene 3
    "random_scene_2.jpg": "https://picsum.photos/id/175/640/480.jpg",
    # generic scene 4
    "random_scene_3.jpg": "https://picsum.photos/id/319/640/480.jpg",
}

DEFAULT_DOWNLOAD_DIR = Path(__file__).resolve().parent.parent / "probe_images"


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class ProbeResult:
    image: str
    size_bytes: int = 0
    status: str = "PENDING"          # OK | ERROR
    error: str = ""
    send_time: Optional[datetime] = None
    receive_time: Optional[datetime] = None
    response_time_s: float = 0.0
    http_status: Optional[int] = None
    classification: str = ""
    item_name: str = ""
    confidence: Optional[float] = None
    bin_color: str = ""
    explanation: str = ""
    category: str = ""               # locally mapped three-bin category
    processing_time_s: Optional[float] = None
    warnings: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Image download
# ---------------------------------------------------------------------------

def fetch_sample_images(dest: Path, force: bool = False) -> List[str]:
    """Download sample images into dest. Returns list of problems."""
    dest.mkdir(parents=True, exist_ok=True)
    problems: List[str] = []
    session = requests.Session()
    session.headers.update({"User-Agent": "SortyxProbe/1.0 (image probe script)"})

    for name, url in SAMPLE_IMAGES.items():
        path = dest / name
        if path.exists() and not force and path.stat().st_size > 1024:
            print(f"  [skip] {name} already present")
            continue
        print(f"  [get ] {name} <- {url}")
        try:
            r = session.get(url, timeout=30)
            r.raise_for_status()
            if not r.content.startswith(b"\xff\xd8") and name.endswith((".jpg", ".jpeg")):
                problems.append(f"{name}: downloaded content is not a JPEG")
            path.write_bytes(r.content)
        except Exception as exc:
            problems.append(f"{name}: download failed ({exc})")
    return problems


def collect_images(directory: Path) -> List[Path]:
    files = [
        p for p in sorted(directory.iterdir())
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
    ]
    return files


# ---------------------------------------------------------------------------
# Local three-bin mapping (mirrors cloud_run_service.map_cloud_run_classification)
# ---------------------------------------------------------------------------

def map_category(classification: str) -> str:
    cls = (classification or "").upper()
    if "GLASS" in cls or "METAL" in cls:
        return "glass_metal"
    if "NON-RECYCLABLE" in cls or "NON_RECYCLABLE" in cls or "NON RECYCLABLE" in cls:
        return "non_recyclable"
    if "RECYCLABLE" in cls:
        return "recyclable"
    return "unmapped"


# ---------------------------------------------------------------------------
# Probe a single image
# ---------------------------------------------------------------------------

def probe_image(path: Path, endpoint: str, timeout: float, session: requests.Session) -> ProbeResult:
    result = ProbeResult(image=path.name)

    try:
        image_bytes = path.read_bytes()
    except OSError as exc:
        result.status, result.error = "ERROR", f"cannot read file: {exc}"
        return result

    result.size_bytes = len(image_bytes)
    if not image_bytes:
        result.status, result.error = "ERROR", "file is empty"
        return result

    data_uri = "data:image/jpeg;base64," + base64.b64encode(image_bytes).decode("utf-8")
    payload = {
        "image_base64": data_uri,
        "location": "probe_script",
        "classification_method": "vertex_ai",
    }

    result.send_time = datetime.now(timezone.utc)
    t0 = time.perf_counter()
    try:
        resp = session.post(
            endpoint,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=(10.0, timeout),
        )
    except requests.exceptions.Timeout:
        result.receive_time = datetime.now(timezone.utc)
        result.response_time_s = time.perf_counter() - t0
        result.status = "ERROR"
        result.error = f"timed out after {timeout:.1f}s"
        return result
    except requests.exceptions.RequestException as exc:
        result.receive_time = datetime.now(timezone.utc)
        result.response_time_s = time.perf_counter() - t0
        result.status = "ERROR"
        result.error = f"request failed: {exc}"
        return result

    result.receive_time = datetime.now(timezone.utc)
    result.response_time_s = time.perf_counter() - t0
    result.http_status = resp.status_code

    if resp.status_code != 200:
        result.status = "ERROR"
        result.error = f"HTTP {resp.status_code}: {resp.text[:200]}"
        return result

    try:
        data = resp.json()
    except ValueError as exc:
        result.status = "ERROR"
        result.error = f"malformed JSON: {exc}"
        return result
    if not isinstance(data, dict):
        result.status, result.error = "ERROR", "response root is not a JSON object"
        return result

    result.status = "OK"
    result.classification = str(data.get("classification") or "")
    result.item_name = str(data.get("item_name") or "")
    try:
        result.confidence = float(data.get("confidence"))
    except (TypeError, ValueError):
        result.warnings.append("missing/invalid confidence")
    result.bin_color = str(data.get("bin_color") or "")
    result.explanation = str(data.get("explanation") or "")
    try:
        result.processing_time_s = float(data.get("processing_time"))
    except (TypeError, ValueError):
        pass
    result.category = map_category(result.classification)

    # Sanity warnings
    if not result.classification:
        result.warnings.append("empty classification")
    if result.category == "unmapped":
        result.warnings.append(f"unmapped classification '{result.classification}'")
    if result.confidence is not None and result.confidence < 0.5:
        result.warnings.append("low confidence")

    return result


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def fmt_dt(dt: Optional[datetime]) -> str:
    return dt.strftime("%H:%M:%S.%f")[:-3] if dt else "-"


def print_result(r: ProbeResult) -> None:
    print(f"\n--- {r.image} ------------------------------------------")
    print(f"  status         : {r.status}")
    if r.status == "ERROR":
        print(f"  error          : {r.error}")
        print(f"  http status    : {r.http_status}")
    else:
        print(f"  classification : {r.classification}  ->  {r.category}")
        print(f"  item           : {r.item_name}")
        conf = f"{r.confidence:.2f}" if r.confidence is not None else "?"
        print(f"  confidence     : {conf}")
        print(f"  bin_color      : {r.bin_color or '-'}")
        print(f"  explanation    : {r.explanation}")
    print(f"  image size     : {r.size_bytes / 1024:.1f} KB")
    print(f"  send time      : {fmt_dt(r.send_time)}")
    print(f"  receive time   : {fmt_dt(r.receive_time)}")
    print(f"  response time  : {r.response_time_s:.2f}s")
    proc = f"{r.processing_time_s:.2f}s" if r.processing_time_s is not None else "-"
    print(f"  server proc    : {proc}")
    for w in r.warnings:
        print(f"  WARNING        : {w}")


def print_summary(results: List[ProbeResult]) -> None:
    ok = [r for r in results if r.status == "OK"]
    bad = [r for r in results if r.status == "ERROR"]
    lat = [r.response_time_s for r in ok]

    print("\n" + "=" * 60)
    print("SUMMARY")
    print("=" * 60)
    print(f"  total images   : {len(results)}")
    print(f"  succeeded      : {len(ok)}")
    print(f"  failed         : {len(bad)}")
    if lat:
        print(f"  latency avg    : {sum(lat) / len(lat):.2f}s")
        print(f"  latency min/max: {min(lat):.2f}s / {max(lat):.2f}s")

    if bad:
        print("\n  ERRORS:")
        for r in bad:
            print(f"    - {r.image}: {r.error}")
    for r in results:
        for w in r.warnings:
            print(f"    ! {r.image}: {w}")

    # Optionally dump JSON report
    return


def save_report(results: List[ProbeResult], out_path: Path) -> None:
    report = []
    for r in results:
        report.append({
            "image": r.image,
            "status": r.status,
            "error": r.error or None,
            "http_status": r.http_status,
            "size_bytes": r.size_bytes,
            "send_time": r.send_time.isoformat() if r.send_time else None,
            "receive_time": r.receive_time.isoformat() if r.receive_time else None,
            "response_time_s": round(r.response_time_s, 3),
            "classification": r.classification or None,
            "item_name": r.item_name or None,
            "confidence": r.confidence,
            "category": r.category or None,
            "warnings": r.warnings,
        })
    out_path.write_text(json.dumps(report, indent=2))
    print(f"\nJSON report saved to: {out_path}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description="Probe the Cloud Run classification endpoint with images.")
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT, help="Classification API URL")
    parser.add_argument("--timeout", type=float, default=60.0, help="Read timeout in seconds")
    parser.add_argument("--dir", type=Path, default=DEFAULT_DOWNLOAD_DIR,
                        help="Directory containing images to probe")
    parser.add_argument("--download-dir", type=Path, default=DEFAULT_DOWNLOAD_DIR,
                        help="Where to store fetched sample images")
    parser.add_argument("--no-download", action="store_true",
                        help="Skip fetching sample images")
    parser.add_argument("--refresh", action="store_true",
                        help="Re-download sample images even if present")
    parser.add_argument("--report", type=Path, default=None,
                        help="Write a JSON report to this path")
    args = parser.parse_args()

    print("Sortyx Cloud Run classification probe")
    print(f"  endpoint : {args.endpoint}")
    print(f"  timeout  : {args.timeout:.1f}s")

    problems: List[str] = []
    if not args.no_download:
        print("\nFetching sample images from the web...")
        problems = fetch_sample_images(args.download_dir, force=args.refresh)
        for p in problems:
            print(f"  [WARN] {p}")

    if args.dir.exists():
        images = collect_images(args.dir)
    elif args.download_dir.exists():
        images = collect_images(args.download_dir)
    else:
        images = []

    if not images:
        print("\nNo images found to probe. Use --dir or let the script download samples.")
        return 1

    print(f"\nProbing {len(images)} image(s)...\n")
    session = requests.Session()
    session.headers.update({"User-Agent": "SortyxProbe/1.0"})

    results: List[ProbeResult] = []
    for img in images:
        res = probe_image(img, args.endpoint, args.timeout, session)
        print_result(res)
        results.append(res)
        time.sleep(0.3)  # be gentle with the endpoint / avoid rate limits

    print_summary(results)

    report_path = args.report or (args.download_dir / "probe_report.json")
    save_report(results, report_path)

    return 1 if any(r.status == "ERROR" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
