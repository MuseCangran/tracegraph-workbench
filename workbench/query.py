"""Call official query APIs and expose their native context without legacy fallback."""
from pathlib import Path
from dataclasses import asdict

import pandas as pd

from .index import records


def load_config(root):
    # The public loader changes process cwd. Use the same initializer without this
    # side effect, then resolve local storage/prompt paths for a web process.
    from graphrag_common.config import load_config as official_load
    from graphrag.config.models.graph_rag_config import GraphRagConfig
    from graphrag.config.defaults import graphrag_config_defaults as defaults
    def absolute(value):
        path = Path(value)
        return str(path if path.is_absolute() else root / path)
    def initialize(**data):
        # Resolve BEFORE GraphRagConfig's validators call Path.resolve().
        for name in ("input_storage", "output_storage", "update_output_storage", "reporting"):
            storage = {**asdict(getattr(defaults, name)), **data.get(name, {})}
            if storage.get("type", "file") == "file" and storage.get("base_dir"):
                storage["base_dir"] = absolute(storage["base_dir"])
            data[name] = storage
        vector = {**asdict(defaults.vector_store), **data.get("vector_store", {})}
        if vector.get("type", "lancedb") == "lancedb" and vector.get("db_uri"):
            vector["db_uri"] = absolute(vector["db_uri"])
        data["vector_store"] = vector
        cache = {**asdict(defaults.cache), **data.get("cache", {})}
        storage = cache.get("storage")
        if storage and storage.get("type", "file") == "file" and storage.get("base_dir"):
            storage["base_dir"] = absolute(storage["base_dir"])
        data["cache"] = cache
        for name in ("basic_search", "local_search", "global_search", "drift_search"):
            for field, value in data.get(name, {}).items():
                if "prompt" in field and isinstance(value, str) and value:
                    data[name][field] = absolute(value)
        return GraphRagConfig(**data)
    return official_load(config_initializer=initialize, config_path=root, set_cwd=False)


def serial(value):
    if isinstance(value, pd.DataFrame):
        return records(value)
    if isinstance(value, dict):
        return {str(k): serial(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [serial(v) for v in value]
    return value


def context_rows(context, key):
    if isinstance(context, dict):
        for name, value in context.items():
            if name == key and isinstance(value, list):
                yield from (row for row in value if isinstance(row, dict))
            elif isinstance(value, (dict, list)):
                yield from context_rows(value, key)
    elif isinstance(context, list):
        for value in context:
            yield from context_rows(value, key)


def resolve_rows(snapshot, context, context_name, table_name):
    by_id = {}
    for row in records(snapshot.tables[table_name]):
        by_id[str(row["id"])] = row
        if row.get("human_readable_id") is not None:
            by_id[str(row["human_readable_id"])] = row
    chosen = {}
    for row in context_rows(context, context_name):
        found = by_id.get(str(row.get("id")))
        if found:
            chosen[found["id"]] = found
    return list(chosen.values())


async def rewrite_followup(config, question, method, history):
    """Make a self-contained query for official engines that ignore conversation history."""
    from graphrag_llm.completion import create_completion
    from graphrag_llm.utils import CompletionMessagesBuilder

    settings = config.get_completion_model_config(
        getattr(config, f"{method}_search").completion_model_id)
    model = create_completion(settings)
    transcript = "\n".join(
        f"{turn.role.value}：{turn.content[:800]}" for turn in history.turns[-9:])
    messages = (CompletionMessagesBuilder()
                .add_system_message("根据对话历史，把用户的当前追问改写为可独立检索的问题。"
                                    "保留实体指代和用户约束；不要回答问题，不要将历史回答当作原文证据。"
                                    "只输出改写后的问题。")
                .add_user_message(f"对话历史：\n{transcript}\n\n当前追问：{question}")
                .build())
    result = await model.completion_async(messages=messages, **settings.call_args)
    rewritten = result.content.strip()
    if not rewritten:
        raise RuntimeError("追问改写返回空问题")
    return rewritten


async def search_with_history(config, tables, question, method, level, history):
    """Use the official GraphRAG engine's native conversation-history parameter."""
    from graphrag.config.embeddings import (
        community_full_content_embedding, entity_description_embedding, text_unit_text_embedding,
    )
    from graphrag.query.factory import (
        get_basic_search_engine, get_drift_search_engine, get_global_search_engine, get_local_search_engine,
    )
    from graphrag.query.indexer_adapters import (
        read_indexer_communities, read_indexer_covariates, read_indexer_entities,
        read_indexer_relationships, read_indexer_report_embeddings, read_indexer_reports,
        read_indexer_text_units,
    )
    from graphrag.utils.api import get_embedding_store, load_search_prompt

    if method == "basic":
        engine = get_basic_search_engine(
            config=config, text_units=read_indexer_text_units(tables["text_units"]),
            text_unit_embeddings=get_embedding_store(config.vector_store, text_unit_text_embedding),
            response_type="multiple paragraphs", system_prompt=load_search_prompt(config.basic_search.prompt),
        )
    elif method == "global":
        engine = get_global_search_engine(
            config=config,
            reports=read_indexer_reports(tables["community_reports"], tables["communities"],
                                         community_level=level, dynamic_community_selection=False),
            entities=read_indexer_entities(tables["entities"], tables["communities"], community_level=level),
            communities=read_indexer_communities(tables["communities"], tables["community_reports"]),
            response_type="multiple paragraphs", dynamic_community_selection=False,
            map_system_prompt=load_search_prompt(config.global_search.map_prompt),
            reduce_system_prompt=load_search_prompt(config.global_search.reduce_prompt),
            general_knowledge_inclusion_prompt=load_search_prompt(config.global_search.knowledge_prompt),
        )
    elif method == "local":
        covariates = tables.get("covariates")
        engine = get_local_search_engine(
            config=config,
            reports=read_indexer_reports(tables["community_reports"], tables["communities"], level),
            text_units=read_indexer_text_units(tables["text_units"]),
            entities=read_indexer_entities(tables["entities"], tables["communities"], level),
            relationships=read_indexer_relationships(tables["relationships"]),
            covariates={"claims": read_indexer_covariates(covariates) if covariates is not None else []},
            description_embedding_store=get_embedding_store(config.vector_store, entity_description_embedding),
            response_type="multiple paragraphs", system_prompt=load_search_prompt(config.local_search.prompt),
        )
    elif method == "drift":
        description_store = get_embedding_store(config.vector_store, entity_description_embedding)
        full_content_store = get_embedding_store(config.vector_store, community_full_content_embedding)
        reports = read_indexer_reports(tables["community_reports"], tables["communities"], level)
        read_indexer_report_embeddings(reports, full_content_store)
        engine = get_drift_search_engine(
            config=config, reports=reports, text_units=read_indexer_text_units(tables["text_units"]),
            entities=read_indexer_entities(tables["entities"], tables["communities"], level),
            relationships=read_indexer_relationships(tables["relationships"]),
            description_embedding_store=description_store, response_type="multiple paragraphs",
            local_system_prompt=load_search_prompt(config.drift_search.prompt),
            reduce_system_prompt=load_search_prompt(config.drift_search.reduce_prompt),
        )
    else:
        raise ValueError("未知查询方式")
    effective_question = (await rewrite_followup(config, question, method, history)
                          if method in ("basic", "drift") else question)
    result = await engine.search(query=effective_question, conversation_history=history)
    return result.response, result.context_data


async def ask(root, snapshot, question, method, level=0, history=None):
    from graphrag.api import query as official
    config = load_config(root)
    tables = snapshot.tables
    args = {"config": config, "query": question, "response_type": "multiple paragraphs"}
    if method == "basic":
        args["text_units"] = tables["text_units"]
    else:
        args.update(entities=tables["entities"], communities=tables["communities"],
                    community_reports=tables["community_reports"], community_level=level)
        if method == "global":
            args["dynamic_community_selection"] = False
        else:
            args.update(text_units=tables["text_units"], relationships=tables["relationships"])
            if method == "local":
                args["covariates"] = tables.get("covariates")
    if history is None:
        answer, native_context = await getattr(official, method + "_search")(**args)
    else:
        answer, native_context = await search_with_history(config, tables, question, method, level, history)
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("官方查询没有返回文本回答。")
    context = serial(native_context)
    sources = []
    for row in resolve_rows(snapshot, context, "sources", "text_units"):
        source = snapshot.source(row["id"])
        sources.append({"id": row["id"], "label": (source["document"] or {}).get("title", row["document_id"]),
                        "excerpt": row["text"], "document_id": row["document_id"],
                        "url": "/api/sources/" + row["id"] + "?index_version=" + snapshot.revision})
    return {"answer": answer, "native_answer": answer, "context": context, "sources": sources,
            "node_ids": [r["id"] for r in resolve_rows(snapshot, context, "entities", "entities")],
            "edge_ids": [r["id"] for r in resolve_rows(snapshot, context, "relationships", "relationships")],
            "method": method, "engine": "microsoft-graphrag-3.3.0", "index_version": snapshot.revision,
            "synthetic": snapshot.synthetic, "generation_used": True}
