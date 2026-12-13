"""The approval step: deciding calls that the weighing escalated with NEEDS_APPROVAL."""

from pathlib import Path
from typing import Any

import pytest

from agent_testkit import Clock, World, make_spell, proposing, write_call
from ushabti import Completion, Summons, SummonsSource, SummonsState, Verdict
from ushabti.models.fake import FakeProvider
from ushabti_agent.runtime import ApprovalError, Decision

DONE = Completion(content="Escalated. Waiting for an operator.")
GUARDED: dict[str, Any] = {
    "dry_run": False,
    "require_approval_for": ["write"],
    "max_actions_per_hour": 5,
}


def operator_summons(summons_id: str = "op-1") -> Summons:
    return Summons(
        id=summons_id,
        source=SummonsSource.OPERATOR,
        reason="Restart the service.",
        field="test-field",
        created_at=Clock().now,
    )


async def escalated(
    tmp_path: Path, *calls: Any, clock: Clock | None = None, **policy: Any
) -> World:
    """A world whose one summons proposed ``calls`` and was escalated."""
    provider = FakeProvider([proposing(*(calls or (write_call(),))), DONE])
    spell = make_spell(weighing={**GUARDED, **policy}, maat=[])
    world = World(tmp_path, provider=provider, spell=spell, clock=clock)
    world.ushabti.submit(operator_summons())
    await world.ushabti.answer_pending()
    summons = world.ushabti.summons("op-1")
    assert summons is not None
    assert summons.state is SummonsState.ESCALATED
    return world


def restarted(world: World, tmp_path: Path) -> World:
    return World(tmp_path, provider=FakeProvider([]), spell=world.spell, clock=world.clock)


async def test_an_escalated_call_awaits_approval_with_what_it_needs_to_run(
    tmp_path: Path,
) -> None:
    world = await escalated(tmp_path)

    (awaiting,) = world.ushabti.awaiting()
    assert awaiting.summons == "op-1"
    assert awaiting.call == "call-1"
    assert awaiting.implement == "noop.write"
    assert awaiting.arguments == {"action": "restart"}
    assert awaiting.field == "test-field"
    assert world.ushabti.awaiting("other") == []
    assert world.of("verdict")[0].payload["field"] == "test-field"


async def test_an_approved_call_is_weighed_again_and_runs_once(tmp_path: Path) -> None:
    world = await escalated(tmp_path)

    (decided,) = await world.ushabti.decide("op-1", approve=True, by="test")

    assert decided.decision is Decision.APPROVED
    assert decided.verdict is Verdict.PASS
    assert decided.ok is True
    assert world.write.calls == [{"action": "restart"}]
    assert world.ushabti.awaiting() == []


async def test_the_approval_is_written_before_the_verdict_and_the_action(tmp_path: Path) -> None:
    world = await escalated(tmp_path)
    before = len(world.entries())

    await world.ushabti.decide("op-1", approve=True, by="test")

    after = world.entries()[before:]
    assert [entry.event.value for entry in after] == ["approval", "verdict", "action", "summons"]
    approval, verdict, action, _ = after
    assert approval.payload == {
        "summons": "op-1",
        "call": "call-1",
        "implement": "noop.write",
        "decision": "approved",
        "by": "test",
        "waited_seconds": 0,
    }
    assert verdict.verdict is Verdict.PASS
    assert verdict.payload["approved"] is True
    assert "approved by an operator" in str(verdict.payload["reason"])
    assert action.payload["call"] == "call-1"


async def test_an_approval_answers_the_escalated_summons(tmp_path: Path) -> None:
    world = await escalated(tmp_path)

    await world.ushabti.decide("op-1", approve=True, by="test")

    summons = world.ushabti.summons("op-1")
    assert summons is not None
    assert summons.state is SummonsState.ANSWERED
    assert summons.detail == "decided by test: call-1 approved"


async def test_a_denied_call_never_runs(tmp_path: Path) -> None:
    world = await escalated(tmp_path)

    (decided,) = await world.ushabti.decide("op-1", approve=False, by="test")

    assert decided.decision is Decision.DENIED
    assert decided.verdict is None
    assert decided.ok is None
    assert world.write.calls == []
    assert world.events()[-2:] == ["approval", "summons"]
    assert world.of("approval")[0].payload["decision"] == "denied"
    summons = world.ushabti.summons("op-1")
    assert summons is not None
    assert summons.detail == "decided by test: call-1 denied"


async def test_a_second_decision_is_a_clear_no_op(tmp_path: Path) -> None:
    world = await escalated(tmp_path)
    await world.ushabti.decide("op-1", approve=True)
    entries = len(world.entries())

    for approve in (True, False):
        with pytest.raises(ApprovalError, match="already decided") as raised:
            await world.ushabti.decide("op-1", approve=approve)
        assert raised.value.status == 409

    assert world.write.calls == [{"action": "restart"}], "it ran once"
    assert len(world.entries()) == entries, "nothing was recorded"


async def test_deciding_what_does_not_await_approval_is_refused(tmp_path: Path) -> None:
    world = await escalated(tmp_path)

    with pytest.raises(ApprovalError) as unknown:
        await world.ushabti.decide("nope", approve=True)
    assert unknown.value.status == 404
    with pytest.raises(ApprovalError) as wrong_call:
        await world.ushabti.decide("op-1", approve=True, call="call-9")
    assert wrong_call.value.status == 409
    assert "has no call awaiting approval" in wrong_call.value.reason
    assert world.of("approval") == []


async def test_a_halt_refuses_an_approval_and_keeps_the_call_waiting(tmp_path: Path) -> None:
    world = await escalated(tmp_path)
    world.ushabti.halt(by="test")

    with pytest.raises(ApprovalError, match="halted") as raised:
        await world.ushabti.decide("op-1", approve=True)

    assert raised.value.status == 409
    assert world.write.calls == []
    assert world.of("approval") == []
    assert len(world.ushabti.awaiting()) == 1


async def test_a_halt_does_not_stop_a_denial(tmp_path: Path) -> None:
    world = await escalated(tmp_path)
    world.ushabti.halt(by="test")

    (decided,) = await world.ushabti.decide("op-1", approve=False)

    assert decided.decision is Decision.DENIED
    assert world.ushabti.awaiting() == []


async def test_a_call_older_than_the_window_expires_instead_of_running(tmp_path: Path) -> None:
    clock = Clock()
    world = await escalated(tmp_path, clock=clock, approval_window_minutes=30)
    clock.advance(minutes=31)

    (decided,) = await world.ushabti.decide("op-1", approve=True)

    assert decided.decision is Decision.EXPIRED
    assert decided.verdict is None
    assert "approval_window_minutes" in (decided.detail or "")
    assert world.write.calls == []
    (approval,) = world.of("approval")
    assert approval.payload["decision"] == "expired"
    assert approval.payload["waited_seconds"] == 31 * 60
    assert world.ushabti.awaiting() == []


async def test_an_approval_still_meets_the_hourly_limit(tmp_path: Path) -> None:
    world = await escalated(tmp_path, max_actions_per_hour=0)

    (decided,) = await world.ushabti.decide("op-1", approve=True)

    assert decided.decision is Decision.APPROVED
    assert decided.verdict is Verdict.REJECT
    assert decided.ok is None
    assert "max_actions_per_hour" in (decided.detail or "")
    assert world.write.calls == []
    assert world.events()[-3:-1] == ["approval", "verdict"]


async def test_one_call_can_be_decided_and_the_summons_waits_for_the_rest(
    tmp_path: Path,
) -> None:
    world = await escalated(tmp_path, write_call("call-1"), write_call("call-2", action="scale"))
    assert [a.call for a in world.ushabti.awaiting("op-1")] == ["call-1", "call-2"]

    await world.ushabti.decide("op-1", approve=False, call="call-1")
    summons = world.ushabti.summons("op-1")
    assert summons is not None
    assert summons.state is SummonsState.ESCALATED, "call-2 still waits"

    (decided,) = await world.ushabti.decide("op-1", approve=True)
    assert decided.call == "call-2"
    assert world.write.calls == [{"action": "scale"}]
    summons = world.ushabti.summons("op-1")
    assert summons is not None
    assert summons.state is SummonsState.ANSWERED


async def test_awaiting_calls_survive_a_restart_and_can_be_approved(tmp_path: Path) -> None:
    world = await escalated(tmp_path)

    again = restarted(world, tmp_path)
    (awaiting,) = again.ushabti.awaiting()
    assert (awaiting.summons, awaiting.call, awaiting.field) == ("op-1", "call-1", "test-field")
    assert awaiting.arguments == {"action": "restart"}

    restored = again.ushabti.summons("op-1")
    assert restored is not None
    assert restored.state is SummonsState.ESCALATED

    (decided,) = await again.ushabti.decide("op-1", approve=True)
    assert decided.verdict is Verdict.PASS
    assert again.write.calls == [{"action": "restart"}]
    answered = again.ushabti.summons("op-1")
    assert answered is not None
    assert answered.state is SummonsState.ANSWERED
    assert again.of("summons")[-1].payload["state"] == "answered"


async def test_a_summons_with_nothing_waiting_is_not_restored(tmp_path: Path) -> None:
    world = await escalated(tmp_path)
    await world.ushabti.decide("op-1", approve=False)

    assert restarted(world, tmp_path).ushabti.summons("op-1") is None


async def test_a_decision_survives_a_restart(tmp_path: Path) -> None:
    world = await escalated(tmp_path)
    await world.ushabti.decide("op-1", approve=True)

    again = restarted(world, tmp_path)

    assert again.ushabti.awaiting() == []
    with pytest.raises(ApprovalError, match="already decided") as raised:
        await again.ushabti.decide("op-1", approve=True)
    assert raised.value.status == 409
    assert again.write.calls == [], "the restart did not run it a second time"


async def test_a_dry_run_spell_never_escalates_so_there_is_nothing_to_approve(
    tmp_path: Path,
) -> None:
    provider = FakeProvider([proposing(write_call()), DONE])
    spell = make_spell(weighing={**GUARDED, "dry_run": True}, maat=[])
    world = World(tmp_path, provider=provider, spell=spell)
    world.ushabti.submit(operator_summons())
    await world.ushabti.answer_pending()

    assert world.ushabti.awaiting() == []
    with pytest.raises(ApprovalError):
        await world.ushabti.decide("op-1", approve=True)
