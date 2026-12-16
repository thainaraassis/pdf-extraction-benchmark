"""Um processo por exportação; não recebe gabaritos e nunca salva o PDF aberto."""

import argparse
import json
import os
import resource
import sys
import time
import traceback
from importlib.metadata import version
from pathlib import Path

from pdf_benchmark.artifacts import sha256, write_json, write_native

ROOT = Path(__file__).resolve().parent.parent


def extract_native(pdf, output, settings):
    import pymupdf

    artifacts = []
    errors = []

    def save(path, value, api, native=True):
        (write_native if native else write_json)(output / path, value)
        artifacts.append({"path": path, "api": api, "kind": "native" if native else "serialized"})

    with pymupdf.open(pdf) as doc:
        for page in doc:
            stem = f"page-{page.number + 1:03d}"
            save(
                f"native/{stem}.txt",
                page.get_text("text", sort=settings["sort"]),
                'Page.get_text("text", sort=False)',
            )
            save(
                f"native/{stem}.json",
                page.get_text("json", sort=settings["sort"]),
                'Page.get_text("json", sort=False)',
            )
            save(
                f"serialized/{stem}.geometry.json",
                {
                    "page_index": page.number,
                    "page_number": page.number + 1,
                    "rect": page.rect,
                    "mediabox": page.mediabox,
                    "cropbox": page.cropbox,
                    "rotation": page.rotation,
                },
                "Page geometry properties",
                False,
            )
            save(f"serialized/{stem}.links.json", page.get_links(), "Page.get_links()", False)
            images = page.get_images(full=True)
            save(f"serialized/{stem}.images.json", images, "Page.get_images(full=True)", False)
            for xref in sorted({entry[0] for entry in images if entry[0] > 0}):
                try:
                    info = doc.extract_image(xref)
                    if not info:
                        raise ValueError("extract_image não retornou imagem")
                    save(
                        f"native/images/{stem}-xref-{xref}.{info['ext']}",
                        info["image"],
                        'Document.extract_image(xref)["image"]',
                    )
                    save(
                        f"serialized/{stem}-xref-{xref}.json",
                        {
                            "metadata": {k: v for k, v in info.items() if k != "image"},
                            "rects": page.get_image_rects(xref, transform=True),
                        },
                        "extract_image metadata + get_image_rects(transform=True)",
                        False,
                    )
                except Exception as exc:
                    errors.append({"page": page.number + 1, "image_xref": xref, "error": repr(exc)})
            # find_tables é testado separadamente da análise de layout 4LLM.
            try:
                tables = page.find_tables(strategy=settings["table_strategy"])
                save(
                    f"serialized/{stem}.tables.json",
                    [
                        {
                            "bbox": t.bbox,
                            "cells": t.cells,
                            "row_count": t.row_count,
                            "col_count": t.col_count,
                            "header": {
                                "bbox": t.header.bbox,
                                "cells": t.header.cells,
                                "names": t.header.names,
                                "external": t.header.external,
                            },
                            "rows": t.extract(),
                        }
                        for t in tables.tables
                    ],
                    "Table properties + Table.extract()",
                    False,
                )
                for index, table in enumerate(tables.tables, 1):
                    save(
                        f"native/tables/{stem}-table-{index:02d}.md",
                        table.to_markdown(),
                        "Table.to_markdown()",
                    )
            except Exception as exc:
                errors.append(
                    {"page": page.number + 1, "api": "find_tables/to_markdown", "error": repr(exc)}
                )
    return artifacts, errors, settings


def extract_llm(pdf, output, export, settings):
    os.environ["TESSDATA_PREFIX"] = str(ROOT / "environments/pymupdf/tessdata")
    import pymupdf4llm
    from pymupdf4llm.ocr import OCRMode

    pymupdf4llm.use_layout(True)
    kwargs = dict(settings)
    mode = kwargs.pop("ocr_mode")
    kwargs["use_ocr"] = OCRMode[mode]
    if mode != "NEVER":
        # Mecanismo oficial explicitamente fixado; nenhum OCR customizado.
        from pymupdf4llm.ocr.tesseract_api import exec_ocr

        kwargs["ocr_function"] = exec_ocr
    if export == "text":
        for key in ["write_images", "embed_images", "image_format"]:
            kwargs.pop(key, None)
        kwargs.update(
            table_format="grid",
            table_max_width=100,
            table_min_col_width=10,
            page_chunks=False,
            header=True,
            footer=True,
            ignore_code=False,
        )
        api, filename = "to_text", "article.txt"
    else:
        image_path = "../native/images" if export == "chunks" else "images"
        (output / "native/images").mkdir(parents=True)
        kwargs["image_path"] = image_path
        if export == "json":
            kwargs["image_dpi"] = 150
            api, filename = "to_json", "article.json"
        else:
            kwargs.update(
                dpi=150,
                header=True,
                footer=True,
                ignore_code=False,
                page_separators=True,
                page_chunks=(export == "chunks"),
            )
            if export == "markdown-html":
                kwargs["table_output"] = "html"
            api, filename = "to_markdown", "article.md"
    # Caminhos relativos são produzidos pela biblioteca; não reescrevemos referências.
    previous = Path.cwd()
    working = output / ("serialized" if export == "chunks" else "native")
    working.mkdir(parents=True, exist_ok=True)
    os.chdir(working)
    try:
        result = getattr(pymupdf4llm, api)(str(pdf), **kwargs)
    finally:
        os.chdir(previous)
    if export == "chunks":
        target, kind = "serialized/page-chunks.json", "serialized"
        write_json(output / target, result)
    else:
        target, kind = f"native/{filename}", "native"
        write_native(output / target, result)
    effective = {
        k: (
            f"OCRMode.{mode}"
            if k == "use_ocr"
            else "pymupdf4llm.ocr.tesseract_api.exec_ocr"
            if k == "ocr_function"
            else v
        )
        for k, v in kwargs.items()
    }
    return (
        [
            {
                "path": target,
                "kind": kind,
                "api": f"pymupdf4llm.{api}",
                "image_files": [
                    str(p.relative_to(output))
                    for p in sorted(output.rglob("*"))
                    if p.is_file() and "images" in p.parts
                ],
            }
        ],
        [],
        effective,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pdf", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--export", required=True)
    args = p.parse_args()
    config = json.loads(args.config.read_text())
    if args.export not in config["exports"]:
        p.error("Exportação fora da configuração")
    pdf, output = args.pdf.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    started = time.perf_counter()
    metadata = {
        "status": "running",
        "config_id": config["id"],
        "export": args.export,
        "input_sha256": sha256(pdf),
        "artifacts": [],
        "errors": [],
    }
    try:
        if config["engine"] == "core":
            artifacts, errors, effective = extract_native(pdf, output, config["settings"])
        else:
            artifacts, errors, effective = extract_llm(pdf, output, args.export, config["settings"])
        metadata.update(
            artifacts=artifacts,
            errors=errors,
            effective_parameters=effective,
            status="partial" if errors else "ok",
        )
    except Exception as exc:
        traceback.print_exc()
        metadata.update(status="error", errors=[{"error": repr(exc)}])
    finally:
        metadata["input_unchanged"] = sha256(pdf) == metadata["input_sha256"]
        if not metadata["input_unchanged"]:
            metadata["status"] = "error"
        metadata["elapsed_seconds"] = time.perf_counter() - started
        metadata["peak_process_rss_bytes"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (
            1 if sys.platform == "darwin" else 1024
        )
        metadata["versions"] = {
            name: version(name) for name in ["pymupdf", "pymupdf4llm", "pymupdf-layout"]
        }
        metadata["files"] = [
            {"path": str(f.relative_to(output)), "sha256": sha256(f), "bytes": f.stat().st_size}
            for f in sorted(output.rglob("*"))
            if f.is_file()
        ]
        write_json(output / "metadata.json", metadata)
    return 0 if metadata["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
