# Ambiente Docling MLX

Docling 2.127.0 com o GraniteDocling 258M convertido para MLX, em Python 3.12. Exige Apple Silicon. Foi usado só no piloto.

| Arquivo | Conteúdo |
| --- | --- |
| `pyproject.toml` | dependências diretas |
| `uv.lock` | versões exatas de todas as dependências |
| `models-manifest.json` | revisão, tamanho e SHA-256 dos pesos de `ibm-granite/granite-docling-258M-mlx` |

Para instalar, a partir da raiz do repositório:

```sh
uv sync --project environments/docling-mlx --frozen
```

Os modelos não estão no repositório. Ao baixá-los de novo, confira os hashes com `models-manifest.json`.

A configuração que usa este ambiente é `configs/pilot/docling-granite-mlx.json`.
