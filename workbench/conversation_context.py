"""Bounded native GraphRAG conversation history with inspectable summaries."""

from graphrag.query.context_builder.conversation_history import ConversationHistory

RECENT_TURNS = 4
COMPACT_AT = 4


async def compact_history(root, previous: str, turns: list[dict]) -> str:
    """Summarize older turns with the configured GraphRAG completion model."""
    from graphrag_llm.completion import create_completion
    from graphrag_llm.utils import CompletionMessagesBuilder

    from .query import load_config

    config = load_config(root)
    settings = config.get_completion_model_config(config.local_search.completion_model_id)
    model = create_completion(settings)
    transcript = "\n".join(f"用户：{turn['question']}\n回答：{turn['response']['answer']}" for turn in turns)
    messages = (CompletionMessagesBuilder()
                .add_system_message("将对话压缩为供后续追问理解的简短中文摘要。保留实体指代、用户目标和已确认约束。"
                                    "回答内容可能有误，不得把它当作原文证据。只输出摘要，控制在 800 字以内。")
                .add_user_message(f"已有摘要：\n{previous or '无'}\n\n新增对话：\n{transcript}")
                .build())
    result = await model.completion_async(messages=messages, **settings.call_args)
    summary = result.content.strip()
    if not summary:
        raise RuntimeError("上下文压缩返回空摘要")
    return summary[:3200]


async def prepare_context(root, conversation: dict, summarizer=compact_history):
    """Return GraphRAG history, UI status and an optional durable summary update."""
    turns = conversation["turns"]
    through = conversation["summary_through"]
    summary = conversation["summary_text"]
    update = None
    compression_error = False
    if len(turns) - through > COMPACT_AT:
        next_through = len(turns) - RECENT_TURNS
        try:
            summary = await summarizer(root, summary, turns[through:next_through])
            through = next_through
            update = (summary, through)
        except Exception:
            compression_error = True
    recent = turns[max(through, len(turns) - RECENT_TURNS):] if compression_error else turns[through:]
    items = []
    if summary:
        items.append({"role": "user", "content": f"此前对话摘要（非原文证据）：{summary}"})
    for turn in recent:
        items.append({"role": "user", "content": turn["question"]})
        items.append({"role": "assistant", "content": turn["response"]["answer"]})
    history = ConversationHistory.from_list(items) if items else None
    state = {"included_turns": len(recent), "compressed_turns": through,
             "summary_text": summary, "compression_error": compression_error}
    return history, state, update
