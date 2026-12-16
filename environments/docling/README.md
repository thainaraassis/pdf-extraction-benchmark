# Ambiente Docling

Docling 2.127.0, RapidOCR 3.9.2 e ONNX Runtime 1.30.0, em Python 3.12.

| Arquivo | Conteúdo |
| --- | --- |
| `pyproject.toml` | dependências diretas |
| `uv.lock` | versões exatas de todas as dependências |
| `models-manifest.json` | nome, tamanho e SHA-256 dos modelos usados (layout, tabelas, OCR e GraniteDocling) |
| `tesseract-manifest.json` | SHA-256 dos modelos do Tesseract usados em uma configuração do piloto |

Para instalar, a partir da raiz do repositório:

```sh
uv sync --project environments/docling --frozen
```

Os modelos não estão no repositório. Ao baixá-los de novo, confira os hashes com `models-manifest.json`.

As configurações que usam este ambiente estão em `configs/experiments/` (D0 e D1) e `configs/pilot/` (`docling-*.json`). A variante MLX do GraniteDocling tem ambiente próprio, em [`../docling-mlx/`](../docling-mlx/).
