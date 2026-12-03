"""Save eval results so runs can be compared later (tuning rounds, the final DESIGN.md run).

Each runner's --save appends one JSON line per case to evals/results/<suite>.jsonl. A line holds the
run id (one per command), time, git commit, models, DEV_MODE, the case name, pass or fail, and the
failure messages. Results hold no private data, so they can be committed."""

import json
import os
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from llm import MODEL, SUBAGENT_MODEL

RESULTS = Path(__file__).parent / "results"
# Extra facts about the last case (its tool calls), set by the runner; save() writes and clears it.
LAST = {}
RUN_ID = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _commit() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                             cwd=Path(__file__).parent, check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", ":/", ":(top,exclude)evals/results"], capture_output=True, text=True,
                               cwd=Path(__file__).parent).stdout.strip()
        return out + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def save(suite: str, case: str, fails: list[str], **extra) -> None:
    """Append one case's result to evals/results/<suite>.jsonl."""
    RESULTS.mkdir(exist_ok=True)
    line = {
        "run_id": RUN_ID,
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "commit": _commit(),
        "model": MODEL.model,
        "subagent_model": SUBAGENT_MODEL.model,
        "dev_mode": bool(os.environ.get("DEV_MODE")),
        "case": case,
        "passed": not fails,
        "fails": fails,
        **LAST,
        **extra,
    }
    LAST.clear()
    with open(RESULTS / f"{suite}.jsonl", "a") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


async def guarded(coro):
    """Await one case's (fails, output). A model or API error (a 429 after the SDK's retries, say)
    fails that case with the error instead of stopping the whole run."""
    try:
        return await coro
    except Exception as e:  # noqa: BLE001
        return [f"error: {type(e).__name__}: {str(e).splitlines()[0][:200]}"], None


@contextmanager
def capture(module, name: str):
    """While active, record what module.<name> (an async data-gathering function the agent's tool
    calls) returned, so a case is checked against the data the agent saw. Fetching the data a
    second time in the eval doubles API calls and can get a different answer (a rate limit, say)."""
    seen = {}
    original = getattr(module, name)

    async def wrapper(*args, **kwargs):
        seen["result"] = await original(*args, **kwargs)
        return seen["result"]

    setattr(module, name, wrapper)
    try:
        yield seen
    finally:
        setattr(module, name, original)
