"""Validate configured providers; real inference requires the explicit --smoke flag."""

import argparse
import json

from workbench.models.providers import ModelError, Provider, ProviderConfig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Call the configured chat, graph extraction and embedding endpoints",
    )
    args = parser.parse_args()
    configs = {}
    statuses = {}
    for kind in ["chat", "extraction", "embedding"]:
        try:
            c = ProviderConfig.from_env(kind)
            configs[kind] = c
            c.validate_ready()
            statuses[kind] = "configured_unverified"
        except ModelError as exc:
            statuses[kind] = exc.code
    missing = any(value != "configured_unverified" for value in statuses.values())
    if missing:
        print(
            json.dumps({
                "status": "configuration_incomplete",
                "model_calls": 0,
                "providers": statuses,
            })
        )
        raise SystemExit(2)
    if not args.smoke:
        print(
            json.dumps({
                "status": "configuration_validated_only",
                "model_calls": 0,
                "models": {k: c.model for k, c in configs.items()},
                "providers": {k: c.provider for k, c in configs.items()},
            })
        )
        return
    embed = Provider(configs["embedding"])
    vectors = embed.embed([
        "ACME-7 设备维护：E100 时检查服务 A。",
        "服务 A 的连通性需要在故障时检查。",
    ])
    chat = Provider(configs["chat"])
    answer = chat.chat([
        {"role": "system", "content": "只根据用户给定事实回答，不添加事实。"},
        {
            "role": "user",
            "content": "合成事实：ACME-7 的 E100 故障要求检查服务 A。应检查哪个服务？",
        },
    ])
    extraction = Provider(configs["extraction"])
    extraction_answer = extraction.chat(
        [
            {
                "role": "user",
                "content": "从“服务 A 依赖组件 B”抽取关系，仅输出 JSON 对象，字段为 source、target、relation。",
            }
        ],
        purpose="graph_extract_smoke",
        json_mode=True,
    )
    print(
        json.dumps(
            {
                "real_model_smoke": True,
                "semantic_quality_evaluated": False,
                "vector_count": len(vectors),
                "dimensions": len(vectors[0]),
                "answer": answer,
                "extraction_answer": extraction_answer,
                "calls": embed.calls + chat.calls + extraction.calls,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
