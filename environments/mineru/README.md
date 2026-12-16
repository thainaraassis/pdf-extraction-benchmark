# Ambiente MinerU

MinerU 4.0.10 e DocVortex 0.5.4, em Python 3.12.

| Arquivo | Conteúdo |
| --- | --- |
| `pyproject.toml` | dependências diretas |
| `uv.lock` | versões exatas de todas as dependências |
| `models-manifest.json` | revisões, tamanho e SHA-256 dos modelos usados |

Para instalar, a partir da raiz do repositório:

```sh
uv sync --project environments/mineru --frozen
```

Os modelos não estão no repositório. Ao baixá-los de novo, confira os hashes com `models-manifest.json`.

As configurações que usam este ambiente estão em `configs/experiments/` (U0 e U1) e `configs/pilot/mineru-matrix.json`.
