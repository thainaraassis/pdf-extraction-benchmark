"""Inspeção de ambiente e teste OCR em pixels sintéticos; não abre os artigos."""

import hashlib
import inspect
import json
import os
import platform
from importlib.metadata import metadata, version
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    model = json.loads((ROOT / "environments/pymupdf/ocr-model.json").read_text())
    path = ROOT / model["path"]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == model["sha256"], (
        "Modelo OCR ausente ou hash diferente"
    )
    os.environ["TESSDATA_PREFIX"] = str(path.parent)
    import pymupdf
    import pymupdf4llm
    from pymupdf4llm.ocr import OCRMode
    from pymupdf4llm.ocr.tesseract_api import exec_ocr

    versions = {n: version(n) for n in ["pymupdf", "pymupdf4llm", "pymupdf-layout"]}
    assert set(versions.values()) == {"1.28.2"}, (
        "APIs verificadas para 1.28.2; rever contrato ao atualizar"
    )
    assert "table_output" in inspect.getsource(pymupdf4llm.to_markdown)
    assert callable(exec_ocr) and OCRMode.FORCE_DROP_OLD == 3
    # Raster branco em memória: só verifica disponibilidade do motor/dados.
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 100, 100), False)
    pix.clear_with(255)
    assert pix.pdfocr_tobytes(language="eng", tessdata=str(path.parent)).startswith(b"%PDF")
    modules = [Path(pymupdf.__file__), Path(pymupdf4llm.__file__), Path(inspect.getfile(exec_ocr))]
    model_files = []
    site = Path(pymupdf4llm.__file__).parent.parent
    for base in [site / "pymupdf4llm", site / "pymupdf"]:
        for f in base.rglob("*.onnx"):
            model_files.append(
                {
                    "path": str(f.relative_to(site)),
                    "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
                }
            )
    print(
        json.dumps(
            {
                "status": "ok",
                "scope": "runtime_check_not_article_extraction",
                "python": platform.python_version(),
                "os": platform.platform(),
                "architecture": platform.machine(),
                "versions": versions,
                "licenses": {
                    n: metadata(n).get("License-Expression") or metadata(n).get("License")
                    for n in versions
                },
                "ocr_model": model,
                "ocr_runtime_smoke": "MuPDF Tesseract accepted English model and blank in-memory raster; not an accuracy measurement",
                "onnx_model_files": model_files,
                "source_sha256": {
                    str(f.relative_to(site)): hashlib.sha256(f.read_bytes()).hexdigest()
                    for f in modules
                },
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
