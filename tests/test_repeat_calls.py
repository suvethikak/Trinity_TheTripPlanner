"""A sub-agent tool called a second time in a run returns REPEAT_CALL, not the data again.
No network, no Gemini: the data functions are faked."""

import asyncio
from types import SimpleNamespace

from agents.tool_context import ToolContext

import llm
from subagents import guide, money, weather


def call(tool, run):
    ctx = ToolContext(context=run, tool_name=tool.name, tool_call_id="c", tool_arguments="{}")
    return asyncio.run(tool.on_invoke_tool(ctx, "{}"))


def test_first_call_counts_per_tool():
    ctx = SimpleNamespace(context=SimpleNamespace())
    assert llm.first_call(ctx, "a") and llm.first_call(ctx, "b")
    assert not llm.first_call(ctx, "a")
    assert ctx.context.tool_calls == {"a": 2, "b": 1}


def test_each_tool_answers_a_repeat_call_with_repeat_call(monkeypatch):
    async def data(*args, **kwargs):
        return {"destination_article": None, "sections": {}, "notes": [], "ok": True}

    for module, name in ((weather, "gather_weather"), (money, "gather_money"), (guide, "gather_guide")):
        monkeypatch.setattr(module, name, data)
    for tool in (weather.get_weather, money.get_money_info, guide.get_guide_sections):
        run = SimpleNamespace(request=None, today=None)
        assert '"ok": true' in call(tool, run)
        assert call(tool, run) == llm.REPEAT_CALL
        assert run.tool_calls == {tool.name: 2}
