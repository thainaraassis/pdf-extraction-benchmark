"""Prepara as fichas de revisão das extrações, sem alterar as saídas."""

import html
import json
from pathlib import Path

from pdf_benchmark.__main__ import ROOT
from pdf_benchmark.artifacts import write_json


def prepare_review(run):
    record = json.loads((run / "run.json").read_text())
    review = run / "review"
    review.mkdir(exist_ok=False)
    evaluations = []
    body = [
        '<!doctype html><meta charset="utf-8"><title>Revisão da extração</title>',
        "<style>body{font:16px system-ui;max-width:1100px;margin:40px auto;padding:0 20px}section{border-top:1px solid #aaa;margin-top:30px}img{max-width:100%}pre{white-space:pre-wrap;background:#f4f4f4;padding:15px}a{overflow-wrap:anywhere}</style>",
        "<h1>Revisão da extração</h1><p>Revisão pendente. Extração concluída não significa conteúdo correto. Os links apontam para outputs inalterados; imagens abaixo são recortes do gabarito.</p>",
    ]
    for config, article in sorted({(j["config_id"], j["article_id"]) for j in record["jobs"]}):
        doc = json.loads((run / "snapshot/annotations" / (article + ".json")).read_text())
        jobs = [j for j in record["jobs"] if (j["config_id"], j["article_id"]) == (config, article)]
        body.append(f"<h2>{html.escape(config)} — {html.escape(article)}</h2>")
        links = []
        for job in jobs:
            folder = ROOT / job["output"]
            body.append(f"<p>{html.escape(job['export'])}: {html.escape(job['status'])}</p>")
            for f in sorted(folder.rglob("*")):
                if f.is_file():
                    links.append(str(f.relative_to(ROOT)))
                    body.append(
                        f'<div><a href="{html.escape(f.as_uri(), quote=True)}">{html.escape(str(f.relative_to(folder)))}</a></div>'
                    )
        items = list(doc["annotations"])
        items += [
            {
                "annotation_id": v["element_id"],
                "kind": v["kind"],
                "regions": v["regions"],
                "expected": {
                    "label": v["label"],
                    "scope": "inventory_only",
                    "check": "Presença, completude visual e página; sem transcrição detalhada.",
                },
            }
            for v in doc["inventory"]
            if v["evaluation_scope"] == "inventory_only"
        ]
        for item in items:
            for job in jobs:
                evaluations.append(
                    {
                        "config_id": config,
                        "export": job["export"],
                        "extraction_status": job["status"],
                        "article_id": article,
                        "annotation_id": item["annotation_id"],
                        "kind": item["kind"],
                        "status": "pending_review",
                        "fidelity": None,
                        "provenance": None,
                        "observed_pages": [],
                        "observed_regions": [],
                        "evidence_output_paths": [],
                        "notes": "",
                        "allowed_verdicts": ["pass", "partial", "fail", "not_assessed"],
                        "available_output_paths": [
                            v for v in links if (ROOT / v).is_relative_to(ROOT / job["output"])
                        ],
                    }
                )
            body.append(
                f"<section><h3>{html.escape(item['annotation_id'])} — {html.escape(item['kind'])}</h3>"
            )
            for region in item["regions"]:
                body.append(
                    f'<p>Página esperada: {region["page"]}</p><img src="{html.escape((ROOT / region["crop_image"]).as_uri(), quote=True)}">'
                )
            body.append(
                "<pre>"
                + html.escape(
                    json.dumps(
                        {
                            "expected": item["expected"],
                            "critical_items": item.get("critical_items", []),
                            "reference_regions": item["regions"],
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                + "</pre></section>"
            )
    write_json(
        review / "evaluation.json",
        {
            "status": "pending_review",
            "automatic_quality_score": None,
            "items": evaluations,
            "limits": [
                "Gabarito parcial; não mede completude de todo o artigo.",
                "Itens de inventário sem transcrição devem ser conferidos adicionalmente.",
                "Nenhuma similaridade aproximada é aprovação automática.",
            ],
        },
    )
    (review / "index.html").write_text("\n".join(body), encoding="utf-8")
