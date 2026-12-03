"""The shared model settings retry 429s (busy shared Vertex capacity) and give up on other errors.
No model calls: a fake model raises the errors."""

import asyncio
import dataclasses
import unittest

from agents import Agent, ModelSettings, Runner, set_tracing_disabled
from agents.items import ModelResponse
from agents.models.interface import Model
from agents.usage import Usage
from openai.types.responses import ResponseOutputMessage, ResponseOutputText

import llm

set_tracing_disabled(True)


class StatusError(Exception):
    def __init__(self, status_code: int):
        super().__init__(f"status {status_code}")
        self.status_code = status_code


class FlakyModel(Model):
    """Raises the given errors in order, then answers "ok"."""

    def __init__(self, errors):
        self.errors, self.calls = list(errors), 0

    async def get_response(self, *args, **kwargs):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        msg = ResponseOutputMessage(id="m1", type="message", role="assistant", status="completed",
                                    content=[ResponseOutputText(type="output_text", text="ok", annotations=[])])
        return ModelResponse(output=[msg], usage=Usage(), response_id=None)

    def stream_response(self, *args, **kwargs):
        raise NotImplementedError


def run_with(model: FlakyModel):
    # The real policy and retry count, without the real waits.
    retry = dataclasses.replace(llm.RETRY, backoff={"initial_delay": 0, "multiplier": 1, "max_delay": 0, "jitter": False})
    agent = Agent(name="t", instructions="say ok", model=model, model_settings=ModelSettings(retry=retry))
    return asyncio.run(Runner.run(agent, "hi"))


class RetryTest(unittest.TestCase):
    def test_settings_use_backoff_and_no_litellm_retries(self):
        self.assertIs(llm.SETTINGS.retry, llm.RETRY)
        self.assertEqual(llm.SETTINGS.extra_args["num_retries"], 0)
        self.assertEqual(llm.RETRY.backoff.multiplier, 2)
        self.assertGreater(llm.RETRY.backoff.initial_delay, 0)

    def test_429_is_retried_until_it_succeeds(self):
        model = FlakyModel([StatusError(429), StatusError(429), StatusError(503)])
        self.assertEqual(run_with(model).final_output, "ok")
        self.assertEqual(model.calls, 4)

    def test_gives_up_after_max_retries(self):
        model = FlakyModel([StatusError(429)] * 10)
        with self.assertRaises(StatusError):
            run_with(model)
        self.assertEqual(model.calls, llm.RETRY.max_retries + 1)

    def test_bad_request_is_not_retried(self):
        model = FlakyModel([StatusError(400)])
        with self.assertRaises(StatusError):
            run_with(model)
        self.assertEqual(model.calls, 1)


if __name__ == "__main__":
    unittest.main()
