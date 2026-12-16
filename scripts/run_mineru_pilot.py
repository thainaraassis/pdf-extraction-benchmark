"""Run the local MinerU pilot matrix, preserving official ZIPs and native files.
Runs offline; the answer key is not read.
"""

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import traceback
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / "environments/mineru"
PYTHON = ENV / ".venv/bin/python"
CONFIGS = [
    ("U0", "flash-auto-local", "flash", "auto"),
    ("U1", "basic-auto-local", "basic", "auto"),
    ("U2", "basic-ocr-local", "basic", "ocr"),
    ("U3", "standard-auto-local", "standard", "auto"),
    ("U4", "standard-ocr-local", "standard", "ocr"),
    ("U5", "advanced-auto-local", "advanced", "auto"),
]


def utc():
    return datetime.now(timezone.utc).isoformat()


def sha(p):
    h = hashlib.sha256()
    with Path(p).open("rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def save(p, d):
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("x") as f:
        json.dump(d, f, indent=2, ensure_ascii=False, default=str)


def inventory(folder):
    return {
        str(p.relative_to(ROOT)): {"sha256": sha(p), "bytes": p.stat().st_size}
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def network_probe():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        with socket.create_connection(s.getsockname(), timeout=2):
            a, _ = s.accept()
            a.close()
    try:
        with socket.create_connection(("1.1.1.1", 443), timeout=2):
            pass
    except PermissionError as e:
        try:
            with os.scandir(ROOT / "annotations") as it:
                next(it, None)
        except PermissionError:
            return {
                "loopback": "passed",
                "external": "EPERM",
                "evaluation_reference": "EPERM",
                "error": str(e),
            }
        raise RuntimeError("Evaluation-reference denial was not demonstrated")
    raise RuntimeError("External network denial was not demonstrated")


def environment(config_path):
    env = {k: os.environ[k] for k in ["HOME", "USER", "LOGNAME", "TMPDIR"] if k in os.environ}
    env.update(
        PATH=str(ENV / ".venv/bin") + ":/usr/bin:/bin:/usr/sbin:/sbin",
        MINERU_HOME=str(ENV / "home"),
        MINERU_CONFIG=str(config_path),
        MINERU_MODEL_SOURCE="local",
        MINERU_MODEL_SMALL_BACKEND="onnx",
        MINERU_MODEL_VLM_ENGINE="llama-cpp",
        MINERU_TABLE_DEVICE="cpu",
        MINERU_PROCESSING_WINDOW_SIZE="2",
        MINERU_INTRA_OP_NUM_THREADS="4",
        MINERU_INTER_OP_NUM_THREADS="1",
        MINERU_PDF_RENDER_THREADS="1",
        MINERU_LOG_LEVEL="DEBUG",
        PYTHONUNBUFFERED="1",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        HF_HOME=str(ENV / "cache/huggingface"),
        XDG_CACHE_HOME=str(ENV / "cache"),
        TORCH_HOME=str(ENV / "cache/torch"),
        OMP_NUM_THREADS="4",
        OPENBLAS_NUM_THREADS="4",
        VECLIB_MAXIMUM_THREADS="4",
        TOKENIZERS_PARALLELISM="false",
    )
    return env


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def stop(p):
    try:
        os.killpg(p.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        p.wait(timeout=8)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait(timeout=8)


def snapshot():
    result = {}
    for key, command in [
        ("swap", ["/usr/sbin/sysctl", "vm.swapusage"]),
        ("vm_stat", ["/usr/bin/vm_stat"]),
        ("pressure", ["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"]),
    ]:
        p = subprocess.run(command, capture_output=True, text=True, timeout=5)
        result[key] = {"returncode": p.returncode, "stdout": p.stdout, "stderr": p.stderr}
    return result


class Monitor:
    def __init__(self, folder):
        self.fp = (folder / "resources.jsonl").open("x")
        self.peak = 0
        self.last = 0
        self.critical = None

    def sample(self, processes, force=False):
        now = time.monotonic()
        if not force and now - self.last < 2:
            return
        self.last = now
        rows = {}
        for p in processes:
            try:
                parent = psutil.Process(p.pid)
                for proc in [parent, *parent.children(recursive=True)]:
                    try:
                        rows[proc.pid] = {
                            "pid": proc.pid,
                            "rss_bytes": proc.memory_info().rss,
                            "name": proc.name(),
                        }
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        total = sum(x["rss_bytes"] for x in rows.values())
        self.peak = max(self.peak, total)
        q = subprocess.run(
            ["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        level = q.stdout.strip() if q.returncode == 0 else None
        self.fp.write(
            json.dumps(
                {
                    "utc": utc(),
                    "processes": list(rows.values()),
                    "sum_rss_bytes": total,
                    "pressure_level": level,
                }
            )
            + "\n"
        )
        self.fp.flush()
        if level == "4":
            self.critical = self.critical or now
            if now - self.critical >= 30:
                raise MemoryError("Critical OS memory pressure persisted for 30 seconds")
        else:
            self.critical = None

    def close(self):
        self.fp.close()


def validate_archive(archive, article, native):
    unpack = native / "files"
    unpack.mkdir()
    with zipfile.ZipFile(archive) as z:
        for item in z.infolist():
            dest = unpack / item.filename
            if not dest.resolve().is_relative_to(unpack.resolve()):
                raise ValueError("Unsafe ZIP path")
            if (item.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("ZIP symlink")
        z.extractall(unpack)
        for item in z.infolist():
            if not item.is_dir():
                assert (unpack / item.filename).read_bytes() == z.read(item.filename)
    middles = list(unpack.rglob("middle_json.json"))
    assert len(middles) == 1, middles
    middle = json.loads(middles[0].read_text())
    idx = [p["page_idx"] for p in middle["pages"]]
    assert idx == list(range(article["page_count"])), idx
    assert middle["schema"] == "docvortex.middle" and middle["schema_version"] == "2.0"
    assert middle.get("is_full_document") is True
    assert list(unpack.rglob("markdown.md")) and list(unpack.rglob("structured_content.json"))
    image_files = [
        p
        for p in unpack.rglob("*")
        if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
    ]
    boxes = 0

    def walk(value):
        nonlocal boxes
        if isinstance(value, dict):
            bbox = value.get("bbox")
            if bbox is not None:
                assert (
                    len(bbox) == 4
                    and all(0 <= x <= 1 for x in bbox)
                    and bbox[2] > bbox[0]
                    and bbox[3] > bbox[1]
                ), bbox
                boxes += 1
            for v in value.values():
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    walk(middle)
    return {
        "pages": idx,
        "is_full_document": True,
        "producer": middle.get("metadata", {}).get("producer"),
        "mineru_effective": middle.get("extensions", {}).get("mineru"),
        "schema": middle["schema"],
        "schema_version": middle["schema_version"],
        "valid_normalized_boxes": boxes,
        "image_files": len(image_files),
        "note": "Technical structure checks, not semantic accuracy or visual completeness.",
    }


def run_job(run, output, cfg, article, timeout):
    code, name, tier, ocr = cfg
    job = run / "jobs" / name / article["article_id"]
    job.mkdir(parents=True)
    native = output / name / article["article_id"] / "native"
    native.mkdir(parents=True, exist_ok=False)
    endpoint = free_port() if tier in ("standard", "advanced") else None
    config = {
        "model": {
            "source": "local",
            "base_dir": str(ROOT / "models/mineru"),
            "small_backend": "onnx",
            "vlm": {
                "engine": "llama-cpp",
                "server_url": f"http://127.0.0.1:{endpoint}" if endpoint else "",
                "max_concurrency": 1,
                "http_timeout": 600,
            },
        },
        "llm_aided": {"features": {"title_leveling": False, "cross_page_table_cell_merge": False}},
    }
    # JSON is valid YAML. This is tool configuration, not a native output.
    config_file = job / "runtime.yaml"
    save(config_file, config)
    env = environment(config_file)
    save(job / "environment.json", env)
    inp = ROOT / article["path"]
    assert sha(inp) == article["sha256"]
    command = [
        str(ENV / ".venv/bin/mineru-kit"),
        "parse",
        str(inp),
        "--pages",
        "all",
        "--tier",
        tier,
        "--ocr-mode",
        ocr,
        "--disable-image-analysis",
        "--format",
        "zip",
        "-o",
        str(native / "result.zip"),
    ]
    server = None
    if endpoint:
        server = [
            str(ENV / ".venv/bin/mineru-kit"),
            "vlm-server",
            "--engine",
            "llama-cpp",
            "--host",
            "127.0.0.1",
            "--port",
            str(endpoint),
            "--parallel",
            "1",
            "--ctx-size",
            "0",
            "--threads",
            "4",
            "--threads-batch",
            "4",
            "--n-gpu-layers",
            "99",
            "--log-verbosity",
            "4",
            "--offline",
        ]
    save(
        job / "commands.json",
        {
            "cli": command,
            "server": server,
            "configuration": {
                "id": name,
                "code": code,
                "tier": tier,
                "ocr_mode": ocr,
                "image_analysis": False,
            },
            "input": article,
            "timeout_seconds": timeout,
            "startup_timeout_seconds": 600,
            "context": "0 requests full GGUF training context, one slot; verify actual server log",
            "seed": "native generation defaults, not explicitly set",
            "cache": "fresh processes; no OS cold-cache claim",
        },
    )
    capture = subprocess.run(
        [
            str(PYTHON),
            "-c",
            "from mineru.config import config; print(config.model_dump_json(indent=2))",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    (job / "effective-config.json").write_text(capture.stdout)
    (job / "config-stderr.log").write_text(capture.stderr)
    capture.check_returncode()
    result = {
        "article": article["article_id"],
        "configuration": name,
        "code": code,
        "tier": tier,
        "ocr_requested": ocr,
        "started_utc": utc(),
        "input_sha256_before": sha(inp),
        "status": "starting",
        "system_before": snapshot(),
    }
    processes = []
    handles = []
    monitor = Monitor(job)
    start = time.monotonic()
    try:
        if server:
            fp = (job / "vlm-server.log").open("wb")
            handles.append(fp)
            p = subprocess.Popen(
                server,
                cwd=ROOT,
                env=env,
                stdout=fp,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            processes.append(p)
            while True:
                monitor.sample(processes)
                if p.poll() is not None:
                    raise RuntimeError("VLM server exited: " + str(p.returncode))
                if time.monotonic() - start > min(600, timeout):
                    raise TimeoutError("VLM startup timeout")
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{endpoint}/health", timeout=1
                    ) as r:
                        if r.status == 200:
                            break
                except Exception:
                    time.sleep(0.5)
            result["server_startup_seconds"] = time.monotonic() - start
            props = urllib.request.urlopen(f"http://127.0.0.1:{endpoint}/props", timeout=5).read()
            (job / "vlm-props.json").write_bytes(props)
        else:
            result["server_startup_seconds"] = 0
        with (job / "stdout.log").open("wb") as out, (job / "stderr.log").open("wb") as err:
            begin = time.monotonic()
            p = subprocess.Popen(
                command, cwd=ROOT, env=env, stdout=out, stderr=err, start_new_session=True
            )
            processes.append(p)
            while p.poll() is None:
                monitor.sample(processes)
                if time.monotonic() - start > timeout:
                    raise TimeoutError("Document deadline exceeded")
                time.sleep(0.5)
            result["cli_wall_seconds"] = time.monotonic() - begin
            result["exit_code"] = p.returncode
            result["status"] = "completed" if p.returncode == 0 else "failed"
        result["processing_wall_seconds"] = time.monotonic() - start
        if result["status"] == "completed":
            result["technical_validation"] = validate_archive(
                native / "result.zip", article, native
            )
    except Exception as e:
        result["status"] = (
            "timeout"
            if isinstance(e, TimeoutError)
            else "resource_stopped"
            if isinstance(e, MemoryError)
            else "failed"
        )
        result["error"] = repr(e)
        (job / "runner-error.log").write_text(traceback.format_exc())
    finally:
        result.setdefault("processing_wall_seconds", time.monotonic() - start)
        for p in reversed(processes):
            stop(p)
        for fp in handles:
            fp.close()
        monitor.close()
        result["peak_sampled_process_tree_sum_rss_bytes"] = monitor.peak
        result["rss_note"] = (
            "Sampled sum of process RSS; shared pages may be counted repeatedly; not total unified GPU memory."
        )
        result["system_after"] = snapshot()
        result["finished_utc"] = utc()
        result["input_sha256_after"] = sha(inp)
        result["outputs"] = inventory(native)
        assert result["input_sha256_after"] == article["sha256"]
        save(job / "result.json", result)
    print(
        json.dumps(
            {
                k: result.get(k)
                for k in ["article", "configuration", "status", "cli_wall_seconds", "error"]
            }
        ),
        flush=True,
    )
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", a.run_id):
        raise ValueError("Invalid run id")
    run = ROOT / "runs/mineru" / a.run_id
    output = ROOT / "outputs/mineru" / a.run_id
    if run.exists() or output.exists():
        raise FileExistsError("Use a new run ID")
    probe = network_probe()
    models = json.loads((ENV / "models-manifest.json").read_text())
    for p, meta in models["files"].items():
        assert sha(ROOT / p) == meta["sha256"], p
    run.mkdir(parents=True)
    output.mkdir(parents=True)
    save(run / "network-probe.json", probe)
    for p in [
        Path(__file__),
        ENV / "models-manifest.json",
        ENV / "requirements.lock.txt",
        ENV / "uv.lock",
        ROOT / "configs/pilot/mineru/offline.sb",
        ROOT / "configs/pilot/mineru-matrix.json",
        ENV / "implementation-manifest.json",
    ]:
        shutil.copy2(p, run / p.name)
    if a.smoke:
        fixture = ROOT / "runs/mineru/preparation-2026-10-02/fixture"
        articles = {
            n: {
                "article_id": "synthetic-" + n,
                "path": str((fixture / (n + ".pdf")).relative_to(ROOT)),
                "sha256": sha(fixture / (n + ".pdf")),
                "page_count": 1,
            }
            for n in ["digital", "raster"]
        }
        jobs = [
            (CONFIGS[0], articles["digital"]),
            (CONFIGS[1], articles["raster"]),
            (CONFIGS[3], articles["raster"]),
            (CONFIGS[5], articles["digital"]),
        ]
    else:
        articles = sorted(
            [json.loads(l) for l in (ROOT / "data/manifest.jsonl").read_text().splitlines()],
            key=lambda x: x["article_id"],
        )
        assert len(articles) == 2
        # Gate the full corpus on completed synthetic tests of every family.
        ready = json.loads((ENV / "smoke-readiness.json").read_text())
        assert ready["ready"] is True
        assert (
            sha(ROOT / "runs/mineru" / ready["run_id"] / "summary.json") == ready["summary_sha256"]
        )
        jobs = [(cfg, article) for cfg in CONFIGS for article in articles]
    save(
        run / "plan.json",
        {
            "smoke": a.smoke,
            "started_utc": utc(),
            "jobs": [{"configuration": c, "article": d} for c, d in jobs],
            "versions": {d.metadata["Name"]: d.version for d in importlib.metadata.distributions()},
            "python": sys.version,
            "platform": platform.platform(),
            "resource_policy": "Critical memory pressure for 30 seconds stops further jobs.",
        },
    )
    results = []
    for cfg, article in jobs:
        result = run_job(run, output, cfg, article, 3600)
        results.append(result)
        if result["status"] == "resource_stopped":
            break
        if a.smoke and result["status"] != "completed":
            break
    save(
        run / "summary.json",
        {
            "results": results,
            "planned": len(jobs),
            "finished_utc": utc(),
            "completed": sum(r["status"] == "completed" for r in results),
            "not_started": len(jobs) - len(results),
        },
    )
    if a.smoke and len(results) == 4 and all(r["status"] == "completed" for r in results):
        save(
            ENV / "smoke-readiness.json",
            {"ready": True, "run_id": a.run_id, "summary_sha256": sha(run / "summary.json")},
        )


if __name__ == "__main__":
    main()
