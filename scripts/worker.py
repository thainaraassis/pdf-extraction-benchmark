"""One native export call; runs under OS denial of network and reference access."""

import argparse
import hashlib
import json
import os
import signal
import socket
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))


def save(p, x):
    p.write_text(json.dumps(x, ensure_ascii=False, indent=2, default=str) + "\n")


def terminate(signum, frame):
    raise SystemExit("Supervisor termination")


signal.signal(signal.SIGTERM, terminate)


def docling(source, out, cfg):
    import torch

    torch.manual_seed(0)
    torch.set_num_threads(4)
    from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import (
        OcrMode,
        PdfPipelineOptions,
        RapidOcrOptions,
        TableStructureV2Options,
    )
    from docling.datamodel.settings import settings
    from docling.document_converter import DocumentConverter, PdfFormatOption
    from docling_core.types.doc import DoclingDocument, ImageRefMode

    model_dir = ROOT / cfg.get("models_dir", "environments/docling/models")
    opts = PdfPipelineOptions(
        artifacts_path=model_dir,
        do_ocr=True,
        do_table_structure=True,
        ocr_options=RapidOcrOptions(
            lang=cfg["ocr"]["lang"],
            mode=OcrMode(cfg["ocr"]["mode"]),
            scale=cfg["ocr_scale"],
            backend=cfg["ocr"]["backend"],
        ),
        generate_page_images=True,
        generate_picture_images=True,
        images_scale=cfg["image_export_scale"],
        accelerator_options=AcceleratorOptions(
            device=AcceleratorDevice(cfg["device"]), num_threads=cfg["threads"]
        ),
        enable_remote_services=False,
        allow_external_plugins=False,
    )
    if cfg["tables"]["model"] == "TableFormer V2":
        opts.table_structure_options = TableStructureV2Options(
            do_cell_matching=cfg["tables"]["do_cell_matching"]
        )
    else:
        assert opts.table_structure_options.mode.value == cfg["tables"]["mode"]
    assert opts.table_structure_options.do_cell_matching == cfg["tables"]["do_cell_matching"]
    settings.debug.profile_pipeline_timings = True
    fmt = PdfFormatOption(pipeline_options=opts)
    save(
        out / "effective-config.json",
        {
            "pipeline_options": opts.model_dump(mode="json", serialize_as_any=True),
            "backend": fmt.backend.__module__ + "." + fmt.backend.__name__,
            "seed": 0,
        },
    )
    converter = DocumentConverter(format_options={InputFormat.PDF: fmt})
    t = time.monotonic()
    converter.initialize_pipeline(InputFormat.PDF)
    init = time.monotonic() - t
    t = time.monotonic()
    result = converter.convert(source, raises_on_error=False)
    conversion = time.monotonic() - t
    native = out / "native"
    native.mkdir()
    d = result.document
    t = time.monotonic()
    d.save_as_json(
        native / "article.json", image_mode=ImageRefMode.REFERENCED, indent=2, ensure_ascii=False
    )
    d.save_as_markdown(
        native / "article.md",
        image_mode=ImageRefMode.REFERENCED,
        page_break_placeholder="<!-- page break -->",
    )
    for kind, values in [("tables", d.tables), ("figures", d.pictures)]:
        for n, value in enumerate(values, 1):
            folder = native / kind
            folder.mkdir(exist_ok=True)
            im = value.get_image(d)
            if im is not None:
                im.save(folder / f"{kind}-{n:02}.png")
            if kind == "tables":
                (folder / f"table-{n:02}.html").write_text(value.export_to_html(doc=d))
    for n, p in d.pages.items():
        folder = native / "pages"
        folder.mkdir(exist_ok=True)
        if p.image is not None:
            p.image.pil_image.save(folder / f"page-{n:02}.png")
    save(native / "confidence.json", result.confidence.model_dump(mode="json"))
    save(native / "timings.json", {k: v.model_dump(mode="json") for k, v in result.timings.items()})
    export = time.monotonic() - t
    restored = DoclingDocument.load_from_json(native / "article.json")
    assert len(restored.pages) == len(d.pages)
    return {
        "status": result.status.value,
        "initialization_seconds": init,
        "conversion_seconds": conversion,
        "export_seconds": export,
        "pages": len(d.pages),
        "json_roundtrip": True,
        "errors": [e.model_dump(mode="json") for e in result.errors],
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--article-id", required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--pages", type=int, required=True)
    p.add_argument("--format", required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    config = json.loads(a.config.read_text())
    c = config["code"]
    params = config["parameters"]
    out = a.output.resolve()
    out.mkdir(parents=True, exist_ok=False)

    def sha(p):
        return hashlib.sha256(p.read_bytes()).hexdigest()

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
    try:
        with socket.create_connection(("1.1.1.1", 443), timeout=2):
            pass
    except PermissionError:
        pass
    else:
        raise RuntimeError("External network not blocked")
    for path in [ROOT / "annotations", ROOT / "reports"]:
        try:
            with os.scandir(path) as scan:
                next(scan, None)
        except PermissionError:
            pass
        else:
            raise RuntimeError("Reference path not blocked: " + str(path))
    save(
        out / "isolation.json",
        {"loopback": "passed", "external": "EPERM", "annotations": "EPERM", "reports": "EPERM"},
    )
    assert sha(a.input) == a.sha256
    start = time.monotonic()
    result = {}
    try:
        if c.startswith("P"):
            from pdf_benchmark.suite_worker import extract_llm

            artifacts, errors, effective = extract_llm(
                a.input.resolve(), out, a.format, params["settings"]
            )
            result = {
                "status": "completed" if not errors else "failed",
                "artifacts": artifacts,
                "errors": errors,
                "effective_parameters": effective,
            }
        elif c.startswith("D"):
            result = docling(a.input.resolve(), out, params)
        elif c.startswith("M"):
            import run_marker_pilot as mk

            article = {
                "article_id": a.article_id,
                "path": str(a.input.resolve()),
                "sha256": a.sha256,
                "page_count": a.pages,
            }
            cfg = dict(params, id=c)
            binary = next((mk.ENV / "bin").rglob("llama-server"))
            result = mk.run_job(out / "logs", out / "output", article, cfg, a.format, 3600, binary)
        else:
            import run_mineru_pilot as mu

            article = {
                "article_id": a.article_id,
                "path": str(a.input.resolve()),
                "sha256": a.sha256,
                "page_count": a.pages,
            }
            result = mu.run_job(
                out / "logs",
                out / "output",
                (c, params["id"], params["tier"], params["ocr_mode"]),
                article,
                3600,
            )
        assert sha(a.input) == a.sha256
        result["input_unchanged"] = True
    except Exception:
        result = {"status": "failed", "error": traceback.format_exc()}
        traceback.print_exc()
    finally:
        result["total_worker_seconds"] = time.monotonic() - start
        save(out / "worker-result.json", result)
    return 0 if result.get("status") in ["completed", "success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
