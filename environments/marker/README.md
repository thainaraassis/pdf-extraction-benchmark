# Ambiente Marker

Marker 2.0.0, em Python 3.12.

| Arquivo | Conteúdo |
| --- | --- |
| `pyproject.toml` | dependências diretas |
| `uv.lock` | versões exatas de todas as dependências |
| `models-manifest.json` | revisões e SHA-256 dos modelos e da fonte tipográfica usados |

Para instalar, a partir da raiz do repositório:

```sh
uv sync --project environments/marker --frozen
```

Os modelos não estão no repositório. Ao baixá-los de novo, confira os hashes com `models-manifest.json`.

As configurações que usam este ambiente estão em `configs/experiments/` (M0 e M1) e `configs/pilot/` (`marker-*.json`).
