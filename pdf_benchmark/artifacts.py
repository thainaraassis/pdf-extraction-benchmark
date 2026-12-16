"""Persistência sem limpeza, reordenação ou reformatação de strings nativas."""

import base64
import hashlib
import json
from pathlib import Path


def sha256(path):
    with Path(path).open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def json_default(value):
    # Tipos geométricos do PyMuPDF têm coordenadas iteráveis. Não usar str(obj).
    if type(value).__module__.startswith("pymupdf") and type(value).__name__ in {
        "Rect",
        "IRect",
        "Point",
        "Matrix",
        "Quad",
    }:
        return {"__type__": type(value).__name__, "values": list(value)}
    if isinstance(value, bytes):
        return {"__type__": "bytes", "base64": base64.b64encode(value).decode("ascii")}
    raise TypeError(f"Tipo não suportado: {type(value).__name__}")


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="") as target:
        json.dump(
            value, target, ensure_ascii=False, indent=2, default=json_default, allow_nan=False
        )
        target.write("\n")


def write_native(path, value):
    """Sem strip(), normalização, pretty-print de JSON ou newline adicional."""
    if not isinstance(value, (str, bytes)):
        raise TypeError("Retorno objeto deve ir para serialized/, não native/.")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as target:
        target.write(value.encode("utf-8") if isinstance(value, str) else value)
