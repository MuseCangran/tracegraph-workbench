"""Multi-turn context is bounded without discarding the original transcript."""

import asyncio


def conversation(count=3, through=0, summary=""):
    return {"turns": [{"question": f"问题{i}", "response": {"answer": f"回答{i}"}} for i in range(count)],
            "summary_text": summary, "summary_through": through}


def test_recent_history_contains_prior_questions_and_answers():
    from workbench.conversation_context import prepare_context

    history, state, update = asyncio.run(prepare_context(None, conversation()))
    assert [turn.content for turn in history.turns] == [
        "问题0", "回答0", "问题1", "回答1", "问题2", "回答2"]
    assert state["included_turns"] == 3
    assert state["compressed_turns"] == 0
    assert update is None


def test_compaction_keeps_recent_turns_and_reports_summary():
    from workbench.conversation_context import prepare_context

    seen = []

    async def summarize(root, previous, turns):
        seen.append([turn["question"] for turn in turns])
        return "前面讨论了人物关系"

    history, state, update = asyncio.run(prepare_context(None, conversation(5), summarize))
    assert seen == [["问题0"]]
    assert state["compressed_turns"] == 1
    assert state["included_turns"] == 4
    assert state["summary_text"] == "前面讨论了人物关系"
    assert "此前对话摘要" in history.turns[0].content
    assert history.turns[-2].content == "问题4"
    assert update == ("前面讨论了人物关系", 1)


def test_failed_compaction_preserves_existing_summary_and_recent_turns():
    from workbench.conversation_context import prepare_context

    async def fail(root, previous, turns):
        raise RuntimeError("model unavailable")

    history, state, update = asyncio.run(prepare_context(None, conversation(12, 3, "旧摘要"), fail))
    assert state["compression_error"] is True
    assert state["compressed_turns"] == 3
    assert state["summary_text"] == "旧摘要"
    assert state["included_turns"] == 4
    assert history.turns[-2].content == "问题11"
    assert update is None
