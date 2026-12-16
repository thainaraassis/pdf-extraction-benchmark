"""Sequential official Marker CLI calls under an OS loopback-only sandbox.

Servers are started explicitly so all logs stay in the run and shutdown is owned
by this runner. No corpus content is sent outside loopback. No gold is read.
"""

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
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

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / "environments/marker"
PYTHON = ENV / ".venv/bin/python"
BASE = dict(
    mode="fast",
    use_llm=False,
    force_ocr=False,
    disable_ocr=False,
    strip_existing_ocr=False,
    paginate_output=True,
    keep_pageheader_in_output=True,
    keep_pagefooter_in_output=True,
    extract_images=True,
    pdftext_workers=1,
)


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
        str(p.relative_to(ROOT)): dict(sha256=sha(p), bytes=p.stat().st_size)
        for p in sorted(folder.rglob("*"))
        if p.is_file()
    }


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def network_probe():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        with socket.create_connection(s.getsockname(), timeout=2) as c:
            a, _ = s.accept()
            a.close()
    try:
        with socket.create_connection(("1.1.1.1", 443), timeout=2):
            pass
    except PermissionError as e:
        return dict(loopback="passed", external="EPERM", error=str(e))
    raise RuntimeError("Required OS external-network denial was not demonstrated")


def environment():
    # Preserve identity; never inherit API keys, proxies or arbitrary settings.
    env = {k: os.environ[k] for k in ["HOME", "USER", "LOGNAME", "TMPDIR"] if k in os.environ}
    env.update(
        PATH=str(ENV / ".venv/bin") + ":/usr/bin:/bin:/usr/sbin:/sbin",
        PYTHONUNBUFFERED="1",
        PYTHON_DOTENV_DISABLED="1",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        HF_HOME=str(ENV / "cache/huggingface"),
        XDG_CACHE_HOME=str(ENV / "cache"),
        MODEL_CACHE_DIR=str(ENV / "models"),
        TORCH_HOME=str(ENV / "cache/torch"),
        FONT_DIR=str(ENV / "models/fonts"),
        FONT_PATH=str(ENV / "models/fonts/GoNotoCurrent-Regular.ttf"),
        OMP_NUM_THREADS="4",
        OPENBLAS_NUM_THREADS="4",
        VECLIB_MAXIMUM_THREADS="4",
        TOKENIZERS_PARALLELISM="false",
        PYTORCH_ENABLE_MPS_FALLBACK="1",
        TORCH_DEVICE="cpu",
        FAST_DETECTOR_DEVICE="cpu",
        FAST_LAYOUT_NUM_THREADS="4",
        FAST_LAYOUT_SERVER_MAX_BATCH="1",
        FAST_LAYOUT_BATCH_SIZE="1",
        FAST_LAYOUT_MODEL_CHECKPOINT=str(ENV / "models/surya_layout2"),
        FAST_ORDER_MODEL_CHECKPOINT=str(ENV / "models/surya_layout2/order"),
        OCR_ERROR_MODEL_CHECKPOINT=str(ENV / "models/ocr_error_detection/2025_02_18"),
        SURYA_INFERENCE_BACKEND="llamacpp",
        SURYA_INFERENCE_PARALLEL="1",
        SURYA_INFERENCE_AUTOSTART="false",
        FAST_LAYOUT_SERVER_AUTOSTART="false",
        OCR_ERROR_SERVER_AUTOSTART="false",
        DETECTOR_SERVER_AUTOSTART="false",
        SURYA_GGUF_LOCAL_MODEL_PATH=str(ENV / "models/surya-ocr-2-gguf/surya-2.gguf"),
        SURYA_GGUF_LOCAL_MMPROJ_PATH=str(ENV / "models/surya-ocr-2-gguf/surya-2-mmproj.gguf"),
    )
    return env


def stop(proc):
    if proc.poll() is None:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=8)


def capture_defaults(env, config, dest):
    code = """
import json, sys, importlib.metadata, platform
from marker.config.crawler import ConfigCrawler
from marker.settings import settings as ms
from surya.settings import settings as ss
from marker.converters.pdf import PdfConverter
cfg=json.loads(sys.argv[1]); crawler=ConfigCrawler()
unknown=set(cfg)-crawler.attr_set
assert not unknown, unknown
classes={}
for family, items in crawler.class_config_map.items():
 for name, entry in items.items():
  if family=='Service': continue
  classes[name]={key:cfg.get(name+'_'+key,cfg.get(key,val[2])) for key,val in entry['config'].items()}
print(json.dumps({'class_options_resolved_from_defaults':classes,'marker_settings':ms.model_dump(),
 'surya_settings':ss.model_dump(),'processor_order':[x.__module__+'.'+x.__name__ for x in PdfConverter.default_processors],
 'packages':{d.metadata['Name']:d.version for d in importlib.metadata.distributions()},
 'python':sys.version,'platform':platform.platform()},default=str,indent=2))
"""
    r = subprocess.run(
        [str(PYTHON), "-c", code, json.dumps(config)],
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    (dest / "defaults-stderr.log").write_text(r.stderr)
    if r.returncode:
        raise RuntimeError(r.stderr)
    save(dest / "effective-configuration.json", json.loads(r.stdout))


def run_job(run_dir, output, article, config, fmt, timeout, binary):
    job_dir = run_dir / "jobs" / config["id"] / article["article_id"] / fmt
    job_dir.mkdir(parents=True, exist_ok=False)
    native = output / config["id"] / article["article_id"] / fmt / "native"
    native.mkdir(parents=True, exist_ok=False)
    cfg = {k: v for k, v in config.items() if k != "id"}
    env = environment()
    ports = {k: port() for k in ["layout", "error", "vlm"]}
    env["FAST_LAYOUT_SERVER_URL"] = f"http://127.0.0.1:{ports['layout']}/v1"
    env["OCR_ERROR_SERVER_URL"] = f"http://127.0.0.1:{ports['error']}/v1"
    env["SURYA_INFERENCE_URL"] = f"http://127.0.0.1:{ports['vlm']}/v1"
    config_file = job_dir / "configuration.json"
    save(config_file, cfg)
    save(job_dir / "environment.json", env)
    capture_defaults(env, cfg, job_dir)
    inp = ROOT / article["path"]
    before = sha(inp)
    assert before == article["sha256"]
    cmd = [
        str(ENV / ".venv/bin/marker_single"),
        str(inp),
        "--config_json",
        str(config_file),
        "--mode",
        cfg["mode"],
        "--output_format",
        fmt,
        "--output_dir",
        str(native),
        "--disable_multiprocessing",
    ]
    servers = [
        (
            "layout",
            [
                str(PYTHON),
                "-m",
                "surya.fast_layout.server",
                "--host",
                "127.0.0.1",
                "--port",
                str(ports["layout"]),
            ],
        )
    ]
    if not cfg["disable_ocr"]:
        servers += [
            (
                "error",
                [
                    str(PYTHON),
                    "-m",
                    "surya.ocr_error.server",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(ports["error"]),
                ],
            ),
            (
                "vlm",
                [
                    str(binary),
                    "-m",
                    env["SURYA_GGUF_LOCAL_MODEL_PATH"],
                    "--mmproj",
                    env["SURYA_GGUF_LOCAL_MMPROJ_PATH"],
                    "-ngl",
                    "99",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(ports["vlm"]),
                    "--parallel",
                    "1",
                    "--ctx-size",
                    "16384",
                    "--alias",
                    "datalab-to/surya-ocr-2",
                    "--jinja",
                    "--threads",
                    "4",
                    "--threads-batch",
                    "4",
                ],
            ),
        ]
    save(
        job_dir / "commands.json",
        dict(
            cli=cmd,
            servers=servers,
            timeout_seconds=timeout,
            server_initialization="eager, fresh per job; measured separately",
            input=article,
            seed="not explicitly set; native defaults recorded",
            native_directory=str(native),
        ),
    )
    result = dict(
        article=article["article_id"],
        configuration=config["id"],
        format=fmt,
        started_utc=utc(),
        input_sha256_before=before,
        status="starting",
        server_startup_seconds={},
    )
    processes = []
    files = []
    started = time.monotonic()
    try:
        for name, scmd in servers:
            fp = (job_dir / f"{name}-server.log").open("wb")
            files.append(fp)
            t = time.monotonic()
            p = subprocess.Popen(
                scmd, env=env, cwd=ROOT, stdout=fp, stderr=subprocess.STDOUT, start_new_session=True
            )
            processes.append(p)
            while True:
                if p.poll() is not None:
                    raise RuntimeError(f"{name} server exited with {p.returncode}")
                if time.monotonic() - t > 600 or time.monotonic() - started > timeout:
                    raise TimeoutError(name + " initialization timeout")
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{ports[name]}/health", timeout=1
                    ) as r:
                        if r.status == 200:
                            break
                except Exception:
                    time.sleep(0.5)
            result["server_startup_seconds"][name] = time.monotonic() - t
        result["initialization_seconds"] = time.monotonic() - started
        with (job_dir / "stdout.log").open("wb") as out, (job_dir / "stderr.log").open("wb") as err:
            t = time.monotonic()
            p = subprocess.Popen(
                cmd, env=env, cwd=ROOT, stdout=out, stderr=err, start_new_session=True
            )
            processes.append(p)
            result["cli_pid"] = p.pid
            try:
                result["exit_code"] = p.wait(timeout=max(1, timeout - (time.monotonic() - started)))
            except subprocess.TimeoutExpired:
                raise TimeoutError("conversion timeout")
            result["cli_wall_seconds"] = time.monotonic() - t
        result["status"] = "completed" if result["exit_code"] == 0 else "failed"
    except Exception as e:
        result["status"] = "timeout" if isinstance(e, TimeoutError) else "failed"
        result["error"] = repr(e)
        (job_dir / "runner-error.log").write_text(traceback.format_exc())
    finally:
        result["processing_wall_seconds"] = time.monotonic() - started
        for p in reversed(processes):
            stop(p)
        for fp in files:
            fp.close()
        result["finished_utc"] = utc()
        result["input_sha256_after"] = sha(inp)
        result["outputs"] = inventory(native)
        assert result["input_sha256_after"] == before
        save(job_dir / "result.json", result)
    print(
        json.dumps(
            {
                k: result.get(k)
                for k in [
                    "article",
                    "configuration",
                    "format",
                    "status",
                    "cli_wall_seconds",
                    "error",
                ]
            }
        ),
        flush=True,
    )
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--synthetic", action="store_true")
    ap.add_argument("--config", choices=["auto", "force", "no-ocr", "all"], default="all")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument(
        "--followup",
        action="store_true",
        help="Balanced both + fast force OCR Hughes matrix",
    )
    a = ap.parse_args()
    if a.followup and (a.synthetic or a.config != "all"):
        ap.error("--followup requires original corpus and --config all")
    if "/" in a.run_id or a.run_id in [".", ".."]:
        raise ValueError("Invalid run ID")
    run_dir = ROOT / "runs/marker" / a.run_id
    output = ROOT / "outputs/marker" / a.run_id
    if run_dir.exists() or output.exists():
        raise FileExistsError("Use a new run ID")
    probe = network_probe()
    manifest = json.loads((ENV / "models-manifest.json").read_text())
    for path, entry in manifest["files"].items():
        if sha(ROOT / path) != entry["sha256"]:
            raise RuntimeError("Model or binary changed: " + path)
    run_dir.mkdir(parents=True)
    output.mkdir(parents=True)
    save(run_dir / "network-check.json", probe)
    for p in [
        Path(__file__),
        ROOT / "configs/pilot/marker-offline.sb",
        ENV / "uv.lock",
        ENV / "pyproject.toml",
        ENV / "models-manifest.json",
        ROOT / "docs/research/PROTOCOLO-AVALIACAO-v1.md",
    ]:
        shutil.copy2(p, run_dir / p.name)
    site = ENV / ".venv/lib/python3.12/site-packages"
    with zipfile.ZipFile(
        run_dir / "installed-sources.zip", "w", compression=zipfile.ZIP_DEFLATED
    ) as z:
        for package in ["marker", "surya", "pdftext"]:
            for p in sorted((site / package).rglob("*.py")):
                z.write(p, p.relative_to(site))
    binary = next((ENV / "bin").rglob("llama-server"))
    hw = {
        k: subprocess.run(
            ["/usr/sbin/sysctl", "-n", k], capture_output=True, text=True
        ).stdout.strip()
        for k in ["machdep.cpu.brand_string", "hw.memsize", "hw.ncpu"]
    }
    save(
        run_dir / "preflight.json",
        dict(
            created_utc=utc(),
            hardware=hw,
            platform=platform.platform(),
            argv=sys.argv,
            model_manifest_sha256=sha(ENV / "models-manifest.json"),
            source_zip_sha256=sha(run_dir / "installed-sources.zip"),
            python=sys.version,
            binary_version=subprocess.run(
                [str(binary), "--version"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=60,
            ).stdout,
            disk_free_bytes=shutil.disk_usage(ROOT).free,
            measurement="startup separately; CLI wall includes imports, parsing, inference, rendering, writes",
            memory_measurement="not measured; no total-RSS claim",
        ),
    )
    if a.synthetic:
        p = ROOT / "runs/marker/preparation-2026-09-22/synthetic.pdf"
        articles = [
            dict(article_id="synthetic", path=str(p.relative_to(ROOT)), sha256=sha(p), page_count=2)
        ]
    else:
        articles = sorted(
            [json.loads(x) for x in (ROOT / "data/manifest.jsonl").read_text().splitlines()],
            key=lambda x: x["article_id"],
        )
    configs = [
        dict(BASE, id="fast-auto-local"),
        dict(BASE, id="fast-force-ocr-local", force_ocr=True),
        dict(BASE, id="fast-no-ocr-local", disable_ocr=True),
    ]
    if a.followup:
        configs = [
            dict(BASE, id="balanced-auto-local", mode="balanced"),
            dict(BASE, id="fast-force-ocr-local", force_ocr=True),
        ]
    if a.config != "all":
        configs = [configs[["auto", "force", "no-ocr"].index(a.config)]]
    save(
        run_dir / "plan.json",
        dict(
            configurations=configs,
            articles=articles,
            formats=["markdown", "json"],
            synthetic=a.synthetic,
            force_scope="Hughes only" if a.followup else "Vermeulen only, or synthetic",
            revision="followup 2026-09-28" if a.followup else "pilot 2026-09-22",
        ),
    )
    results = []
    for config in configs:
        for article in articles:
            force_article = "Hughes" if a.followup else "Vermeulen"
            if (
                config["force_ocr"]
                and not a.synthetic
                and force_article not in article["article_id"]
            ):
                continue
            for fmt in ["markdown", "json"]:
                r = run_job(run_dir, output, article, config, fmt, a.timeout, binary)
                results.append(r)
                if r["status"] != "completed" and not a.followup:
                    save(run_dir / "summary.json", results)
                    raise SystemExit("Stopped after failure; evidence preserved")
    save(run_dir / "summary.json", results)
    save(run_dir / "run-manifest.json", inventory(run_dir))


if __name__ == "__main__":
    main()
