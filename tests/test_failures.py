"""Faults that a run of several days will meet: broken streams, a busy container, files still being written."""

import asyncio

import pytest
import taskbridge
from fake_model import say
from test_flow import BUSY, FINDING, report, rig  # noqa: F401  (rig is a fixture)


def overloaded(keep, kind="overloaded_error"):
    """HTTP 200, then an error event after `keep` ordinary ones."""
    return {**say(""), "raw": (keep, [{"type": "error", "error": {"type": kind, "message": "Overloaded"}}])}


BAD = {
    "error after the start": overloaded(1), "error first": overloaded(0), "empty stream": {**say(""), "raw": (0, [])},
    "no start": {**say(""), "raw": (0, [{"type": "message_stop"}])},
}


def write(text):
    return [
        say("", ("write_file", {"path": "out/answer.txt", "content": text})),
        say("", ("finish", {"summary": text, "deliverables": ["out/answer.txt"]})),
    ]


def scripted(steps, reviews):
    """Plays `steps` for the solver (the last one for ever); review n reports `reviews[n]`."""
    left, rounds = [*BUSY, *steps], list(reviews)  # a shorter job would not be reviewed

    def policy(v):
        if "report" in v["tools"]:
            if "Your focus: engineering judgement" in v["system"]:
                return report()
            return report(rounds.pop(0) if rounds else [], "cost is 10; 8 looks possible")
        return left.pop(0) if len(left) > 1 else left[0]

    return policy


def disk(got):
    path = got["work"] / "out/answer.txt"
    return path.read_text() if path.exists() else None


@pytest.mark.parametrize("bad", BAD.values(), ids=BAD)
@pytest.mark.parametrize("where", ["solve", "fix"])
async def test_a_broken_stream_is_tried_again(rig, monkeypatch, bad, where):  # noqa: F811
    monkeypatch.setattr("ple.llm.RETRY_WAITS", (0, 0))
    monkeypatch.setenv("OPTIMISE", "0")
    half = say("", ("write_file", {"path": "out/answer.txt", "content": "half-done"}))
    steps = [bad, *write("good")] if where == "solve" else [*write("draft"), half, bad, *write("good")]
    got = await rig(scripted(steps, [[FINDING] if where == "fix" else []]))
    assert (got["type"], got["final_message"], disk(got)) == ("done", "good", "good")


async def test_a_final_error_event_is_not_tried_for_ever(rig, monkeypatch):  # noqa: F811
    monkeypatch.setattr("ple.llm.RETRY_WAITS", (0, 0))
    steps = [*write("draft"), say("", ("write_file", {"path": "out/answer.txt", "content": "half-done"}))]
    got = await asyncio.wait_for(rig(scripted([*steps, overloaded(1, "billing_error")], [[FINDING]])), 60)
    assert (got["type"], got["final_message"], disk(got)) == ("done", "draft", "draft")


@pytest.mark.parametrize("word, nth", [("sha256sum", 1), ("sha256sum", 3), ("tar -cPf", 1), ("tar -cPf", 3)])
async def test_one_failed_request_to_the_container_ends_nothing(rig, monkeypatch, word, nth):  # noqa: F811
    real, seen = taskbridge.Session.exec, []

    async def flaky(self, command, timeout_sec=120):
        if command.startswith(word):
            seen.append(command)
            if len(seen) == nth:
                raise taskbridge.TaskError("the task container is not answering")
        return await real(self, command, timeout_sec)

    monkeypatch.setattr(taskbridge.Session, "exec", flaky)
    steps = [*write("draft"), *write("fixed"), *write("cheap"), *write("repaired")]
    got = await rig(scripted(steps, [[{**FINDING, "severity": "major"}], [FINDING], []]))
    assert got["final_message"] == disk(got) == "repaired"


async def test_a_file_still_being_written_does_not_lose_the_draft(rig):  # noqa: F811
    writer = "head -c 30000000 /dev/zero > out/run.log; (for i in $(seq 1500); do echo x >> out/run.log; sleep 0.002; done)"
    steps = [
        say("", ("write_file", {"path": "out/answer.txt", "content": "good"})),
        say("", ("bash", {"command": f"{writer} >/dev/null 2>&1 &"})),
        say("", ("finish", {"summary": "good", "deliverables": ["out"]})),
        say("", ("write_file", {"path": "out/answer.txt", "content": "half-done"})),
        say("I give up", stop="end_turn"),
    ]
    got = await rig(scripted(steps, [[FINDING]]))
    assert got["final_message"] == disk(got) == "good"
