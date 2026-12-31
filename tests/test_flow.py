"""End to end: the real server, SDKs and tools against a strict scripted model."""

import asyncio
import json
import pathlib
import shutil

import fake_model
import pytest
import taskbridge
import websockets
from evaluator import run_task
from fake_model import say

import harness
from ple.tools import WORK

FINDING = {"severity": "hard", "requirement": "answer is 42", "location": "out/answer.txt", "evidence": "6*7=42", "fix": "write 42"}


def finish(cwd, summary, name="answer.txt"):
    return ("finish", {"summary": summary, "deliverables": [f"out/{name}"]})


def report(findings=(), objective="none"):
    return say("", ("report", {"requirements_checked": ["r1: pass"], "findings": list(findings), "objective": objective}))


@pytest.fixture
def rig(monkeypatch, tmp_path):
    """Returns `go(policy, ...)`, which runs one task and reports what happened."""
    servers = []

    async def go(policy, model="claude-opus-5-6", instruction="Work out 6*7 into out/answer.txt", **kw):
        fake = fake_model.serve(policy)
        servers.append(fake)
        base = f"http://127.0.0.1:{fake.server_port}"
        for k, v in {
            "MODEL_NAME": model, "ANTHROPIC_BASE_URL": base, "ANTHROPIC_API_KEY": "k", "MODEL_BASE_URL": f"{base}/v1",
            "MODEL_API_KEY": "k",
        }.items():
            monkeypatch.setenv(k, v)
        await asyncio.to_thread(shutil.rmtree, evaluator_tmp(), True)
        work = tmp_path / "app"
        work.mkdir(exist_ok=True)
        (work / "input.csv").write_text("a,b\n6,7\n")
        async with websockets.serve(
            lambda ws: taskbridge._session(ws, harness.solve), "127.0.0.1", 0, max_size=16 << 20, ping_interval=None
        ) as server:
            port = next(iter(server.sockets)).getsockname()[1]
            got = await run_task(f"ws://127.0.0.1:{port}", instruction, work, **kw)
        got["events"] = [json.loads(t[4:]) for t in got["logs"] if t.startswith("PLE ")]
        got["work"], got["fake"] = work, fake
        for line in got["logs"]:  # shown by pytest when a test fails
            print(line[:600])
        print("refused:", fake.refused)
        return got

    yield go
    for s in servers:
        s.shutdown()


def evaluator_tmp() -> pathlib.Path:
    import evaluator

    return evaluator.host_path(WORK)


def names(got):
    return [e["ev"] for e in got["events"]]


def solver_script(steps):
    """Plays `steps` for the solver, one per request, and the last one for ever."""
    state = {"n": 0}

    def play():
        reply = steps[min(state["n"], len(steps) - 1)]
        state["n"] += 1
        return reply

    return play


BUSY = [say("", ("bash", {"command": f"echo {i}"})) for i in range(7)]  # enough work to earn a review


@pytest.mark.parametrize("model", ["claude-opus-5-6", "gemini-4-hydrogen"])
async def test_review_finding_is_fixed(rig, model):
    solver = solver_script([
        *BUSY,
        say("", ("write_file", {"path": "out/answer.txt", "content": "41"}), ("read_file", {"path": "input.csv"})),
        say("", finish("", "The answer is 41.")),
        say("", ("edit_file", {"path": "out/answer.txt", "old_text": "41", "new_text": "42"})),
        say("", finish("", "The answer is 42.")),
    ])
    reviews = []

    def policy(v):
        if "report" not in v["tools"]:
            return solver()
        assert "write_file" not in v["tools"]
        if v["turns"] == 0:
            return say("", ("read_file", {"path": "out/answer.txt"}))
        reviews.append(v["results"][0])
        return report([FINDING] if "41" in v["results"][0] else [])

    got = await rig(policy, model)
    assert got["type"] == "done" and got["final_message"] == "The answer is 42."
    assert (got["work"] / "out/answer.txt").read_text() == "42"
    assert not got["fake"].refused
    assert len(reviews) == 3  # two lenses, then one re-check
    assert got["usage"] and all(u["model"] == model for u in got["usage"])
    rounds = [e for e in got["events"] if e["ev"] == "round"]
    assert [(r["name"], r["kept"]) for r in rounds] == [("fix1", True)]


async def test_missing_and_broken_deliverables_come_back(rig):
    solver = solver_script([
        say("", ("write_file", {"path": "out/answer.txt", "content": ""})),
        say("", ("finish", {"summary": "s", "deliverables": ["out/answer.txt", "out/none.json"]})),
        say("", ("write_file", {"path": "out/answer.txt", "content": "42"})),
        say("", finish("", "42")),
    ])
    got = await rig(lambda v: solver())
    gates = [e for e in got["events"] if e["ev"] == "gate"]
    assert any("is empty" in b for b in gates[0]["blockers"]) and any("does not exist" in b for b in gates[0]["blockers"])
    assert not gates[1]["blockers"]
    assert got["final_message"] == "42" and "review" not in names(got)  # trivial: no review


async def test_reviewer_cannot_change_files(rig):
    solver = solver_script([*BUSY, say("", ("write_file", {"path": "out/answer.txt", "content": "42"})), say("", finish("", "42"))])

    def policy(v):
        if "report" not in v["tools"]:
            return solver()
        return report() if v["turns"] else say("", ("bash", {"command": "echo broken > out/answer.txt"}))

    got = await rig(policy)
    assert (got["work"] / "out/answer.txt").read_text() == "42"
    assert "rollback" in names(got)


async def test_optimise_round_that_fails_is_rolled_back(rig):
    solver = solver_script([
        *BUSY, say("", ("write_file", {"path": "out/answer.txt", "content": "42"})), say("", finish("", "42")),
        say("", ("write_file", {"path": "out/answer.txt", "content": "half-done"})),
        say("I give up."),
    ])
    got = await rig(lambda v: report(objective="cost 10, bound 8") if "report" in v["tools"] else solver())
    assert (got["work"] / "out/answer.txt").read_text() == "42" and got["final_message"] == "42"
    last = [e for e in got["events"] if e["ev"] == "round"][-1]
    assert last["name"] == "optimise1" and not last["kept"]


@pytest.mark.parametrize("model", ["claude-opus-5-6", "gemini-4-hydrogen"])
async def test_compaction_keeps_the_register(rig, monkeypatch, model):
    monkeypatch.setenv("COMPACT_AT_TOKENS", "60" if "gemini" in model else "1500")
    seen = []

    def policy(v):
        if "report" in v["tools"]:
            return report()
        seen.append(v["first"])
        if not v["may_call"]:
            return say("NOTES: write 42 next")
        if "NOTES: write 42 next" in v["first"]:
            return say("", ("write_file", {"path": "out/answer.txt", "content": "42"}), finish("", "42"))
        return say("", ("write_file", {"path": f"{WORK}/register.md", "content": "R1 answer=42"}))

    got = await rig(policy, model)
    assert got["final_message"] == "42" and "compact" in names(got) and not got["fake"].refused
    assert "R1 answer=42" in seen[-1] and "Work out 6*7" in seen[-1]


async def test_model_trouble_is_survived(rig, monkeypatch):
    monkeypatch.setattr("ple.llm.RETRY_WAITS", (0, 0, 0))
    steps = iter([
        {"text": "overloaded", "calls": (), "stop": "", "status": 529}, {**say("half"), "drop": True},
        say("no", stop="refusal"), say("cut", ("bash", {"command": "echo cut"}), stop="max_tokens"),
        say("", ("nonsense", {})), say("", ("bash", {})), say("thinking about it"),
        say("", ("write_file", {"path": "out/answer.txt", "content": "42"}), finish("", "42")),
    ])
    got = await rig(lambda v: next(steps))
    assert got["final_message"] == "42" and not got["fake"].refused


async def test_dead_model_still_delivers_accepted_files(rig, monkeypatch):
    monkeypatch.setattr("ple.llm.RETRY_WAITS", (0,))
    solver = solver_script([
        *BUSY, say("", ("write_file", {"path": "out/answer.txt", "content": "42"})), say("", finish("", "42")),
        say("", ("write_file", {"path": "out/answer.txt", "content": "half"})),
        {"text": "gone", "calls": (), "stop": "", "status": 403},
    ])
    got = await rig(lambda v: report([FINDING]) if "report" in v["tools"] else solver())
    assert got["type"] == "done" and got["final_message"] == "42"
    assert (got["work"] / "out/answer.txt").read_text() == "42"


async def test_gateway_that_refuses_an_option(rig, monkeypatch):
    monkeypatch.setattr("ple.llm.ClaudeChat.refused", set())

    def policy(v):
        if '"ttl"' in json.dumps(v["raw"]):
            raise fake_model.Bad("system.0.cache_control.ephemeral.ttl: Extra inputs are not permitted")
        if "output_config" in v["raw"]:
            raise fake_model.Bad("output_config: Extra inputs are not permitted")
        return say("", ("write_file", {"path": "out/answer.txt", "content": "42"}), finish("", "42"))

    got = await rig(policy)
    assert got["final_message"] == "42" and len(got["fake"].refused) == 2


async def test_conversation_the_api_rejects_is_restarted(rig):
    def policy(v):
        if v["turns"] == 0:
            return say("", ("bash", {"command": "echo poison"}))
        if "Your notes so far" in v["first"]:
            return say("", ("write_file", {"path": "out/answer.txt", "content": "42"}), finish("", "42"))
        raise fake_model.Bad("messages.1.content.0: Could not process image")

    def first_then_notes(v):
        if v["turns"] == 0 and "Your notes so far" in v["first"]:
            return say("", ("write_file", {"path": "out/answer.txt", "content": "42"}), finish("", "42"))
        return policy(v)

    got = await rig(first_then_notes)
    assert got["final_message"] == "42" and "restart" in names(got)


@pytest.mark.parametrize("limit, cap", [(12, "0"), (21600, "12")])
async def test_time_fence_ends_with_the_draft(rig, monkeypatch, limit, cap):
    monkeypatch.setenv("TASK_SEC_CAP", cap)

    def policy(v):
        if v["turns"] == 0:
            return say("", ("write_file", {"path": "out/answer.txt", "content": "42"}))
        return say("still checking", ("bash", {"command": f"sleep 0.3; echo {v['turns']}"}))

    got = await asyncio.wait_for(rig(policy, seconds=limit), 60)
    assert got["type"] == "done"
    assert (got["work"] / "out/answer.txt").read_text() == "42"
    draft = next(e for e in got["events"] if e["ev"] == "draft")
    assert draft["reason"] == "fence" and any(f.endswith("out/answer.txt") for f in draft["files"])


async def test_dollar_cap_ends_the_task(rig, monkeypatch):
    monkeypatch.setenv("TASK_USD_CAP", "0.03")

    def policy(v):
        if v["turns"] == 0 and "report" not in v["tools"]:
            return say("", ("write_file", {"path": "out/answer.txt", "content": "42"}))
        return say("", ("bash", {"command": f"echo {v['turns']}"}))

    got = await asyncio.wait_for(rig(policy), 90)
    assert got["type"] == "done" and (got["work"] / "out/answer.txt").read_text() == "42"
    assert next(e for e in got["events"] if e["ev"] == "draft")["reason"] == "fence"
    assert 0.015 <= got["events"][-1]["usd"] <= 0.036  # one call may overshoot, not more


async def test_cancel_sends_done(rig):
    got = await asyncio.wait_for(
        rig(lambda v: say("working", ("bash", {"command": "sleep 1"})), seconds=600, cancel_after=3), 30
    )
    assert got["type"] == "done"
