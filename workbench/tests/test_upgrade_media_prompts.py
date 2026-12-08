"""Validate the examples actually sent to the table planner and image provider."""

import json
from types import SimpleNamespace

from workbench.agent.controller import decide_next
from workbench.agent.tool_contracts import EvidenceLedger, QueryTable
from workbench.domain.contracts import AgentConfig
from workbench.models.vision import VisionImage, VisionRequest, inspect_images
from workbench.tests.test_agent_media_tools import media_platform, tool_context


def test_upgrade_table_planner_sends_valid_column_arguments(tool_context):
    prompts = []

    def reply(messages, purpose, json_mode):
        prompts.append(messages[0]["content"])
        return '{"action":"answer","task_id":"original"}'

    provider = SimpleNamespace(config=SimpleNamespace(max_input_bytes=24000), chat=reply)
    tool_context.agent_config = AgentConfig()
    tool_context.provider = lambda kind: provider
    ledger = EvidenceLedger(evidence=[{
        "evidence_id": "E1", "spans": [{"kind": "table", "block_id": "block"}],
    }])
    decide_next(tool_context, ledger)

    prompt, = prompts
    example, _ = json.JSONDecoder().raw_decode(prompt[prompt.index('{"table_id":'):])
    action = QueryTable(name="query_table", **example)
    assert action.columns == ["B", "C"]
    assert [(item.column, item.operator) for item in action.filters] == [("A", "eq")]


def test_upgrade_vision_prompt_binds_observation_to_each_supplied_image(media_platform):
    asset_ids = ["first", "second"]

    def reply(messages, purpose, json_mode):
        prompt = messages[0]["content"]
        example, _ = json.JSONDecoder().raw_decode(prompt[prompt.index('{"observations":'):])
        observations = example["observations"]
        assert [item["asset_id"] for item in observations] == asset_ids
        for item in observations:
            assert set(item) == {"asset_id", "text", "uncertainty"}
            item.update(text="blue rectangle", uncertainty="medium")
        return json.dumps(example)

    provider = SimpleNamespace(config=SimpleNamespace(kind="vision", key="test"), run_id="r", chat=reply)
    request = VisionRequest([VisionImage(asset_id, media_platform[-1]) for asset_id in asset_ids], "read the diagram")
    assert [item.asset_id for item in inspect_images(provider, request)] == asset_ids
