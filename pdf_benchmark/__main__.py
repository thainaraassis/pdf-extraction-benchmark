"""Use: uv run python -m pdf_benchmark verify [--report runs/setup.json]."""

import argparse
import hashlib
import json
import platform
import sys
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent


def verify_manifest(manifest: Path, root: Path) -> list[dict]:
    """Verifica identidade dos arquivos sem produzir texto para o gabarito."""
    results = []
    seen = set()
    for number, line in enumerate(manifest.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        item = {"manifest_line": number, "status": "error"}
        try:
            record = json.loads(line)
            article_id = record["article_id"]
            item["article_id"] = article_id
            if not isinstance(article_id, str) or not article_id:
                raise ValueError("article_id inválido")
            if article_id in seen:
                raise ValueError("article_id duplicado")
            seen.add(article_id)
            relative = Path(record["path"])
            path = (root / relative).resolve()
            if relative.is_absolute() or not path.is_relative_to(root.resolve()):
                raise ValueError("O PDF deve estar dentro do repositório")
            item["path"] = record["path"]
            with path.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            item["sha256"] = digest
            if digest != record["sha256"]:
                raise ValueError("SHA-256 diferente do manifesto")
            with path.open("rb") as source:
                reader = PdfReader(source)
                pages = len(reader.pages)
            item["page_count"] = pages
            if pages != record["page_count"]:
                raise ValueError("Número de páginas diferente do manifesto")
            item["status"] = "ok"
        except (OSError, ValueError, KeyError, TypeError) as exc:
            item["error"] = str(exc)
        except Exception as exc:
            # Um PDF ilegível não deve impedir a inspeção dos demais.
            item["error"] = f"{type(exc).__name__}: {exc}"
        results.append(item)
    if not results:
        raise ValueError("Manifesto vazio")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["verify"])
    parser.add_argument("--manifest", type=Path, default=ROOT / "data/manifest.jsonl")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    try:
        results = verify_manifest(args.manifest, ROOT)
    except (OSError, ValueError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
    report = {
        "schema_version": "0.1",
        "operation": "setup_verification_not_extraction_benchmark",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "python": platform.python_version(),
            "os": platform.platform(),
            "architecture": platform.machine(),
            "pypdf": version("pypdf"),
        },
        "articles": results,
        "status": "ok" if all(r["status"] == "ok" for r in results) else "error",
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        # Exclusivo: não substitui um registro de execução anterior.
        with args.report.open("x", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")
    for result in results:
        print(
            f"{result['status'].upper()}: {result.get('article_id', '?')} — "
            f"{result.get('error', str(result.get('page_count')) + ' páginas; hash confere')}"
        )
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
