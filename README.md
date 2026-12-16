# Benchmark de extração de artigos em PDF

Comparação de ferramentas que convertem artigos científicos em PDF para texto estruturado. Foi
feita para escolher o extrator da plataforma de avaliação de risco de viés desenvolvida no
Trabalho de Conclusão de Curso.

- Plataforma: https://github.com/thainaraassis/tcc
- Página do trabalho: https://thainaraassis.github.io/tcc

## Por que comparar

A plataforma não envia o PDF aos modelos de linguagem, envia o conteúdo extraído dele. Isso
permite conferir se os trechos citados pelo modelo existem no artigo e mostrá-los ao revisor na
página correta. Para isso, o extrator precisa preservar o texto, as tabelas e a posição de cada
elemento no documento.

## O que foi comparado

Quatro ferramentas, em sete configurações. Elas diferem principalmente no uso de reconhecimento
óptico de caracteres (OCR) e na identificação da estrutura das tabelas.

A comparação final usou 20 artigos. Antes dela, um piloto com dois artigos testou mais
configurações de cada ferramenta e serviu para escolher as sete.

| Ferramenta | Versão | Configurações |
| --- | --- | --- |
| PyMuPDF4LLM | 1.28.2 | análise de layout, sem novo OCR |
| Docling | 2.127.0 | Standard com RapidOCR, com TableFormer V1 *accurate* ou TableFormer V2 |
| Marker | 2.0.0 | *fast*, com OCR automático ou forçado |
| MinerU | 4.0.10 | Standard, com seleção automática do modo de leitura ou com OCR |

## Resultados

Taxas médias de acerto por artigo e tempo médio para gerar as saídas de um artigo. Os percentuais
se referem aos itens selecionados para avaliação, não à correção integral dos documentos.

| Código | Ferramenta e configuração | Markdown: texto | Markdown: células | JSON: texto | JSON: células | Tempo (min) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| P0 | PyMuPDF4LLM, sem novo OCR | 77,50% | 62,87% | 41,67% | 65,00% | 0,11 |
| D0 | Docling, TableFormer V1 *accurate* | 75,83% | 81,71% | 75,83% | 81,71% | 0,77 |
| D1 | Docling, TableFormer V2 | 75,83% | 58,17% | 75,83% | 58,17% | 0,72 |
| M0 | Marker *fast*, OCR automático | 77,50% | 20,72% | 77,50% | 20,72% | 10,78 |
| M1 | Marker *fast*, OCR forçado | 95,00% | 87,16% | 95,00% | 87,16% | 59,13 |
| U0 | MinerU Standard, modo automático | 86,67% | 86,57% | 85,00% | 86,57% | 1,79 |
| **U1** | **MinerU Standard, com OCR** | **98,33%** | **98,57%** | **96,67%** | **98,57%** | **7,84** |

**O extrator escolhido foi o MinerU Standard com OCR**, pelas taxas de acerto em texto e em
células de tabelas, pelas informações de localização dos elementos e pelo tempo de processamento
bem menor que o do Marker com OCR forçado.

A escolha vale para as ferramentas, configurações e artigos avaliados.

## Organização do repositório

| Pasta | Conteúdo |
| --- | --- |
| `pdf_benchmark/` | código que chama o PyMuPDF e grava as saídas |
| `scripts/` | execução das ferramentas: `scripts/run.py` roda as chamadas em ordem e `worker.py` faz cada uma |
| `configs/` | `experiments/`: as sete configurações da comparação final, um arquivo por código; `pilot/`: as configurações testadas no piloto |
| `environments/` | dependências e registro de modelos de cada ferramenta, em ambientes separados |
| `reports/final/` | métricas da comparação final por configuração e por artigo, comparação entre pares e tempos |
| `tests/` | testes do script de execução |

