"""Planeja por padrão. Só --execute processa os artigos do benchmark."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from pdf_benchmark.__main__ import ROOT, verify_manifest
from pdf_benchmark.artifacts import sha256, write_json

ENV = ROOT / "environments/pymupdf"


def configurations():
    setup = json.loads((ROOT / "configs/pilot/setup.json").read_text())
    return [
        (ROOT / path, json.loads((ROOT / path).read_text()))
        for path in setup["parser_configurations"]
    ]


def plan(selected=None):
    records = {
        x["article_id"]: x
        for x in map(json.loads, (ROOT / "data/manifest.jsonl").read_text().splitlines())
    }
    jobs = []
    available = configurations()
    if selected and selected not in {c["id"] for _, c in available}:
        raise ValueError(f"Configuração desconhecida: {selected}")
    for path, config in available:
        if selected and selected != config["id"]:
            continue
        for article in config["article_ids"]:
            for export in config["exports"]:
                jobs.append(
                    {
                        "config_id": config["id"],
                        "config": str(path.relative_to(ROOT)),
                        "article_id": article,
                        "pdf": records[article]["path"],
                        "export": export,
                        "timeout": config["timeout_seconds_per_export"],
                    }
                )
    return jobs


def preflight():
    results = verify_manifest(ROOT / "data/manifest.jsonl", ROOT)
    if any(x["status"] != "ok" for x in results):
        raise RuntimeError(f"Corpus inválido: {results}")
    from scripts.validate_annotations import validate

    for f in (ROOT / "annotations").glob("CD*.json"):
        document = json.loads(f.read_text())
        errors = validate(document)
        if errors or document["review_status"] != "approved":
            raise RuntimeError(f"Gabarito inválido: {f.name}: {errors}")
    if not (ENV / ".venv/bin/python").exists():
        raise RuntimeError("Instale o ambiente isolado conforme docs/SETUP-PYMUPDF.md")
    env = dict(os.environ, TESSDATA_PREFIX=str(ENV / "tessdata"))
    check = subprocess.run(
        [str(ENV / ".venv/bin/python"), "-m", "pdf_benchmark.suite_preflight"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if check.returncode:
        raise RuntimeError(check.stdout + check.stderr)
    return {"corpus": results, "runtime": json.loads(check.stdout), "runtime_stderr": check.stderr}


def execute(jobs, run_id, checks):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", run_id):
        raise ValueError("ID deve usar apenas letras, números, _ e - (até 80 caracteres).")
    run = ROOT / "runs" / run_id
    out = ROOT / "outputs/pymupdf-suite" / run_id
    if run.exists() or out.exists():
        raise FileExistsError("ID já existe; resultados anteriores não são sobrescritos.")
    run.mkdir(parents=True)
    out.mkdir(parents=True)
    snapshot = run / "snapshot"
    snapshot.mkdir()
    files = [
        ROOT / "data/manifest.jsonl",
        ROOT / "configs/pilot/setup.json",
        ROOT / "uv.lock",
        ENV / "pyproject.toml",
        ENV / "uv.lock",
        ENV / "ocr-model.json",
    ]
    files += (
        list((ROOT / "configs/pilot").glob("*.json"))
        + list((ROOT / "pdf_benchmark").glob("*.py"))
        + list((ROOT / "annotations").glob("CD*.json"))
    )
    for source in files:
        target = snapshot / source.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    write_json(run / "preflight.json", checks)
    write_json(run / "plan.json", jobs)
    outcomes = []
    for job in jobs:
        key = f"{job['config_id']}/{job['article_id']}/{job['export']}"
        log = run / "logs" / (key + ".log")
        log.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(ENV / ".venv/bin/python"),
            "-m",
            "pdf_benchmark.suite_worker",
            "--pdf",
            str(ROOT / job["pdf"]),
            "--config",
            str(snapshot / job["config"]),
            "--output",
            str(out / key),
            "--export",
            job["export"],
        ]
        print(f"Executando {key}", flush=True)
        try:
            with log.open("xb") as target:
                result = subprocess.run(
                    cmd, cwd=ROOT, stdout=target, stderr=subprocess.STDOUT, timeout=job["timeout"]
                )
            status = "ok" if result.returncode == 0 else "error_or_partial"
        except subprocess.TimeoutExpired:
            status = "timeout"
        logfile = log.read_text(errors="replace")
        ocr_events = re.findall(r"OCR on page.number=(\d+)/(\d+)\.", logfile)
        outcome = dict(
            job,
            status=status,
            log=str(log.relative_to(ROOT)),
            output=str((out / key).relative_to(ROOT)),
            ocr_invocations_from_library_log=[
                {"page_index": int(a), "page_number": int(b)} for a, b in ocr_events
            ],
            ocr_observation="Log da biblioteca indica invocação; não certifica reconhecimento de caracteres. Ausência de linha não prova ausência de OCR se a execução falhou.",
        )
        write_json(run / "jobs" / (key + ".json"), outcome)
        outcomes.append(outcome)
    inputs_unchanged = all(
        x["status"] == "ok" for x in verify_manifest(ROOT / "data/manifest.jsonl", ROOT)
    )
    status = (
        "ok" if inputs_unchanged and all(x["status"] == "ok" for x in outcomes) else "incomplete"
    )
    write_json(
        run / "run.json",
        {
            "run_id": run_id,
            "completed_at": datetime.now(timezone.utc).isoformat(),
            "status": status,
            "inputs_unchanged": inputs_unchanged,
            "jobs": outcomes,
        },
    )
    from pdf_benchmark.suite_review import prepare_review

    prepare_review(run)
    return 0 if status == "ok" else 1


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--preflight", action="store_true")
    p.add_argument("--execute", action="store_true")
    p.add_argument("--config")
    p.add_argument("--run-id")
    args = p.parse_args()
    try:
        jobs = plan(args.config)
        if args.execute:
            if not args.run_id:
                p.error("--execute exige --run-id")
            return execute(jobs, args.run_id, preflight())
        if args.preflight:
            print(json.dumps(preflight(), ensure_ascii=False, indent=2))
        else:
            print(
                json.dumps(
                    {"mode": "plan_only_no_extraction", "exports": len(jobs), "jobs": jobs},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
