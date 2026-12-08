"""Persistent local conversations use synthetic responses and no model calls."""

import pytest


def response(answer):
    return {"answer": answer, "sources": [], "context": {}, "method": "local", "index_version": "rev-1"}


def test_conversations_survive_new_store_instances_and_search_questions(tmp_path):
    from workbench.conversations import ConversationStore

    store = ConversationStore(tmp_path)
    chat = store.create("rev-1")
    store.rename(chat["id"], "研究线索")
    store.append(chat["id"], "谁在 Acme 工作？", "local", response("Alice"))

    reopened = ConversationStore(tmp_path)
    assert reopened.get(chat["id"])["turns"][0]["response"]["answer"] == "Alice"
    assert [item["id"] for item in reopened.list("Acme")] == [chat["id"]]
    assert reopened.list("不存在") == []


def test_branch_copies_only_prefix_and_preserves_original(tmp_path):
    from workbench.conversations import ConversationStore

    store = ConversationStore(tmp_path)
    chat = store.create("rev-1")
    store.append(chat["id"], "第一问", "local", response("第一答"))
    store.append(chat["id"], "第二问", "global", response("第二答"))

    branch = store.branch(chat["id"], 1)
    assert branch["parent_id"] == chat["id"]
    assert branch["branch_turn"] == 1
    assert [turn["question"] for turn in store.get(branch["id"])["turns"]] == ["第一问"]
    assert [turn["question"] for turn in store.get(chat["id"])["turns"]] == ["第一问", "第二问"]


def test_delete_removes_only_selected_conversation(tmp_path):
    from workbench.conversations import ConversationStore

    store = ConversationStore(tmp_path)
    first = store.create("rev-1")
    second = store.create("rev-1")
    store.delete(first["id"])
    with pytest.raises(KeyError):
        store.get(first["id"])
    assert store.get(second["id"])["id"] == second["id"]


def test_first_question_titles_new_conversation_without_overwriting_custom_title(tmp_path):
    from workbench.conversations import ConversationStore

    store = ConversationStore(tmp_path)
    fresh = store.create("rev-1")
    custom = store.create("rev-1", "手动标题")
    store.append(fresh["id"], "Alice 在哪里工作？", "local", response("Acme"))
    store.append(custom["id"], "另一个问题", "local", response("回答"))
    assert store.get(fresh["id"])["title"] == "Alice 在哪里工作？"
    assert store.get(custom["id"])["title"] == "手动标题"
