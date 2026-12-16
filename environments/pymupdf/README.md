# Ambiente PyMuPDF

PyMuPDF, PyMuPDF4LLM e PyMuPDF Layout 1.28.2, em Python 3.12.

| Arquivo | Conteúdo |
| --- | --- |
| `pyproject.toml` | dependências diretas |
| `uv.lock` | versões exatas de todas as dependências |
| `ocr-model.json` | origem, licença e SHA-256 do modelo inglês do Tesseract usado no OCR |

Para instalar, a partir da raiz do repositório:

```sh
uv sync --project environments/pymupdf --frozen
```

O modelo de OCR não está no repositório. Ao baixá-lo de novo, confira o hash com `ocr-model.json`.

As configurações que usam este ambiente estão em `configs/experiments/` (P0) e `configs/pilot/` (`pymupdf-*.json`).
