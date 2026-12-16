"""Sequential runner of the final comparison; synthetic test runs do not count as the main run."""

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONF = ROOT / "configs/experiments"
REPORT = ROOT / "reports/eval20-execution-preparation-v1"


def sha(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def save(p, x):
    p.parent.mkdir(parents=True, exist_ok=True)
    temp = p.with_suffix(p.suffix + ".tmp")
    temp.write_text(json.dumps(x, ensure_ascii=False, indent=2, default=str) + "\n")
    temp.replace(p)


def read(p):
    return json.loads(p.read_text())


MINIMUM_FREE_DISK_BYTES = 15_000_000_000
CALL_DISK_FLOOR_BYTES = 3 * 1024**3


def supervised_wait(proc, timeout=3600):
    """Enforce the protocol deadline and preserve room for logs and swap."""
    start = time.monotonic()
    while proc.poll() is None:
        reason = None
        if time.monotonic() - start >= timeout:
            reason = "timeout"
        elif shutil.disk_usage(ROOT).free < CALL_DISK_FLOOR_BYTES:
            reason = "resource_stopped"
        if reason:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            return reason, proc.returncode
        time.sleep(0.5)
    return ("completed" if proc.returncode == 0 else "failed"), proc.returncode


def env_for(cfg):
    sys.path.insert(0, str(ROOT / "scripts"))
    if cfg["code"].startswith("M"):
        import run_marker_pilot as m

        return m.environment()
    if cfg["code"].startswith("U"):
        import run_mineru_pilot as m

        return m.environment(CONF / "unused-runtime.yaml")
    env = {k: os.environ[k] for k in ["HOME", "USER", "LOGNAME", "TMPDIR"] if k in os.environ}
    base = ROOT / "environments" / cfg["environment"]
    env.update(
        PATH=str(base / ".venv/bin") + ":/usr/bin:/bin:/usr/sbin:/sbin",
        PYTHONUNBUFFERED="1",
        PYTHON_DOTENV_DISABLED="1",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        HF_HOME=str(base / "cache/huggingface"),
        XDG_CACHE_HOME=str(base / "cache"),
        OMP_NUM_THREADS="4",
        OPENBLAS_NUM_THREADS="4",
        VECLIB_MAXIMUM_THREADS="4",
        TOKENIZERS_PARALLELISM="false",
    )
    return env


def verify_lock():
    lock = read(REPORT / "runtime-lock.json")
    assert not lock["environment_problems"]
    for code, h in lock["configs"].items():
        assert sha(CONF / (code + ".json")) == h, code
    assert sha(CONF / "execution-order.json") == lock["order_sha256"]
    assert sha(ROOT / "data/derived/eval20-v1/inputs.json") == lock["input_manifest_sha256"]
    assert (
        sha(ROOT / "annotations/eval20-gold-v1/manifest.sha256.json")
        == lock["reference_manifest_sha256"]
    )
    for p, h in lock["resource_files"].items():
        assert sha(Path(p)) == h, p
    for name, e in lock["environments"].items():
        ep = ROOT / "environments" / name
        assert sha(ep / "uv.lock") == e["uv_lock_sha256"]
        assert sha((ep / ".venv/bin/python").resolve()) == e["python_binary_sha256"]
        for p, h in e["implementation_files"].items():
            assert sha(ROOT / p) == h, p
        q = subprocess.run(
            [
                str(ep / ".venv/bin/python"),
                "-c",
                "import importlib.metadata as m,json;print(json.dumps({d.metadata['Name']:d.version for d in m.distributions()}))",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(q.stdout) == e["packages"], name + " packages changed"
    return lock


def validate(out, code, fmt, expected_pages):
    r = read(out / "worker-result.json")
    assert r["status"] in ["completed", "success"], r.get("error", r["status"])
    if code[0] == "P":
        p = out / "native" / ("article.json" if fmt == "json" else "article.md")
        assert p.is_file()
        if fmt == "json":
            data = json.loads(p.read_text())
            assert data["page_count"] == expected_pages and len(data["pages"]) == expected_pages
    elif code[0] == "D":
        data = json.loads((out / "native/article.json").read_text())
        assert (out / "native/article.md").is_file() and r["json_roundtrip"]
        assert len(data["pages"]) == expected_pages == r["pages"]
    elif code[0] == "M":
        files = [
            p
            for p in (out / "output").rglob("*.json" if fmt == "json" else "*.md")
            if not p.stem.endswith("_meta")
        ]
        assert len(files) == 1, files
        if fmt == "json":
            for p in files:
                data = json.loads(p.read_text())
                assert data["block_type"] == "Document" and len(data["children"]) == expected_pages
                assert all(c["block_type"] == "Page" for c in data["children"])
    else:
        assert r["technical_validation"]["is_full_document"] and r["technical_validation"][
            "pages"
        ] == list(range(expected_pages))
    return {"native_format_valid": True, "semantic_accuracy_evaluated": False}


def ensure_no_previous_main_attempt(root):
    for p in (root / "runs/eval20").glob("*/plan.json"):
        if not read(p).get("smoke", False):
            raise RuntimeError(
                "A main attempt already exists: "
                + str(p)
                + ". A new round must be a separate, documented run."
            )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--smoke", action="store_true")
    p.add_argument("--run-id", required=True)
    p.add_argument("--configs", nargs="+")
    args = p.parse_args()
    assert re.fullmatch(r"[a-z0-9-]+", args.run_id)
    if not args.smoke:
        assert not args.configs, "Main matrix cannot be filtered"
    assert shutil.disk_usage(ROOT).free >= MINIMUM_FREE_DISK_BYTES, (
        "Preparation requires at least 15 GB free before loading model servers"
    )
    lock = verify_lock()
    if args.smoke:
        codes = args.configs or ["P0", "D0", "D1", "M0", "M1", "U0", "U1"]
        jobs = []
        for code in codes:
            cfg = read(CONF / (code + ".json"))
            for fixture in ["digital", "raster"]:
                source = ROOT / "runs/mineru/preparation-2026-10-02/fixture" / (fixture + ".pdf")
                jobs.append(
                    {
                        "article_id": "synthetic-" + fixture,
                        "config_id": code,
                        "neutral_id": code,
                        "input_path": str(source),
                        "input_sha256": sha(source),
                        "page_count": 1,
                        "formats": cfg["formats"],
                        "config_path": str(CONF / (code + ".json")),
                        "config_sha256": sha(CONF / (code + ".json")),
                    }
                )
    else:
        ready = read(REPORT / "readiness.json")
        assert ready["technical_preparation_passed"], ready
        assert ready["runtime_lock_sha256"] == sha(REPORT / "runtime-lock.json")
        for name, h in ready["code_files"].items():
            assert sha(ROOT / name) == h, name
        assert shutil.disk_usage(ROOT).free >= ready["minimum_free_disk_bytes"], (
            "Insufficient free disk space for the planned round"
        )
        gold = read(ROOT / "annotations/eval20-gold-v1/reference.json")
        assert gold["ready_for_scoring"] and gold["human_validated_items"] == 949
        for s, h in read(ROOT / "annotations/eval20-gold-v1/manifest.sha256.json")["files"].items():
            assert sha(ROOT / "annotations/eval20-gold-v1" / s) == h
        ensure_no_previous_main_attempt(ROOT)
        jobs = read(CONF / "execution-order.json")["jobs"]
    run = ROOT / "runs/eval20" / args.run_id
    if run.exists():
        raise FileExistsError("Run folder already exists: " + str(run))
    run.mkdir(parents=True)
    save(
        run / "plan.json",
        {
            "smoke": args.smoke,
            "jobs": jobs,
            "runtime_lock_sha256": sha(REPORT / "runtime-lock.json"),
            "code_files": {
                str(p.relative_to(ROOT)): sha(p)
                for p in [
                    ROOT / "scripts/run.py",
                    ROOT / "scripts/worker.py",
                    ROOT / "configs/experiments/offline.sb",
                ]
            },
            "started_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    results = []
    halt = None
    for j in jobs:
        for fmt in j["formats"]:
            if shutil.disk_usage(ROOT).free < CALL_DISK_FLOOR_BYTES:
                halt = "Free disk below 3 GiB; remaining calls not started"
                break
            cfg = read(Path(j["config_path"]))
            assert sha(Path(j["config_path"])) == j["config_sha256"]
            source = ROOT / j["input_path"]
            assert sha(source) == j["input_sha256"]
            name = j["article_id"] + "--" + j["neutral_id"] + "--" + fmt
            out = run / "calls" / name
            command = [
                "/usr/bin/sandbox-exec",
                "-f",
                str(CONF / "offline.sb"),
                cfg["python"],
                str(ROOT / "scripts/worker.py"),
                "--config",
                j["config_path"],
                "--input",
                str(source),
                "--article-id",
                j["article_id"],
                "--sha256",
                j["input_sha256"],
                "--pages",
                str(j["page_count"]),
                "--format",
                fmt,
                "--output",
                str(out),
            ]
            entry = {
                "article_id": j["article_id"],
                "config_id": j["config_id"],
                "neutral_id": j["neutral_id"],
                "format": fmt,
                "status": "running",
                "command": command,
                "input_sha256": j["input_sha256"],
                "started_at": datetime.now(timezone.utc).isoformat(),
            }
            results.append(entry)
            save(
                run / "summary.json",
                {
                    "smoke": args.smoke,
                    "results": results,
                    "planned_pairs": len(jobs),
                    "planned_calls": sum(len(j["formats"]) for j in jobs),
                    "finished": False,
                },
            )
            log = run / "logs"
            log.mkdir(exist_ok=True)
            start = time.monotonic()
            with (
                (log / (name + ".stdout")).open("wb") as stdout,
                (log / (name + ".stderr")).open("wb") as stderr,
            ):
                proc = subprocess.Popen(
                    command,
                    cwd=ROOT,
                    env=env_for(cfg),
                    stdout=stdout,
                    stderr=stderr,
                    start_new_session=True,
                )
                try:
                    entry["status"], entry["exit_code"] = supervised_wait(proc, 3600)
                except BaseException:
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=20)
                    entry["status"] = "interrupted"
                    save(run / "interrupted.json", entry)
                    raise
            entry["wall_seconds"] = time.monotonic() - start
            entry["finished_at"] = datetime.now(timezone.utc).isoformat()
            entry["input_unchanged"] = sha(source) == j["input_sha256"]
            if entry["status"] == "completed":
                try:
                    entry["validation"] = validate(out, j["config_id"], fmt, j["page_count"])
                except Exception as exc:
                    entry.update(status="validation_failed", error=repr(exc))
            entry["outputs"] = {
                str(f.relative_to(run)): sha(f) for f in sorted(out.rglob("*")) if f.is_file()
            }
            save(
                run / "summary.json",
                {
                    "smoke": args.smoke,
                    "results": results,
                    "planned_pairs": len(jobs),
                    "planned_calls": sum(len(j["formats"]) for j in jobs),
                    "finished": False,
                },
            )
            print(
                json.dumps(
                    {
                        k: v
                        for k, v in entry.items()
                        if k
                        in ["article_id", "config_id", "format", "status", "wall_seconds", "error"]
                    }
                ),
                flush=True,
            )
            if entry["status"] == "resource_stopped":
                halt = "Resource limit reached; remaining calls not started"
                break
            if args.smoke and entry["status"] != "completed":
                halt = "Smoke failure; fix integration before main round"
                break
        if halt:
            break
    save(
        run / "summary.json",
        {
            "smoke": args.smoke,
            "results": results,
            "planned_pairs": len(jobs),
            "planned_calls": sum(len(j["formats"]) for j in jobs),
            "finished": not halt,
            "halt": halt,
            "not_started_calls": sum(len(j["formats"]) for j in jobs) - len(results),
        },
    )
    return 1 if halt else 0


if __name__ == "__main__":
    raise SystemExit(main())
