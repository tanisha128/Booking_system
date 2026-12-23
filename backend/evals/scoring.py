"""Turns finished conversations into the three numbers that matter.

booking success rate: of the scenarios that should change bookings, how many ended with
    exactly the right bookings.
wrong-booking rate: of all scenarios, how many left bookings in a state nobody asked for.
    This is the harmful failure. Simply failing to book is not a wrong booking.
handoff precision: of the handoffs the agent made, how many were called for. Recall is
    reported too, because a missed urgent call matters more than an extra handoff.
"""

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from evals.scenarios import Existing, Scenario, Want
from receptionist.modules.agent.policies import claims_a_change
from receptionist.modules.calls.models import HandoffReason

TOOL_LATENCY_BUDGET_MS = 300


@dataclass(frozen=True)
class FinalBooking:
    service: str
    staff: str
    start: str  # local, YYYY-MM-DDTHH:MM


@dataclass
class Transcript:
    """What really happened on one simulated call."""

    scenario_id: str
    bookings: list[FinalBooking] = field(default_factory=list)
    other_patients_changed: bool = False
    handoff_reasons: list[str] = field(default_factory=list)
    replies: list[str] = field(default_factory=list)
    tool_calls: list[str] = field(default_factory=list)
    tool_log: list[dict[str, Any]] = field(default_factory=list)  # for reading failures
    false_claims_blocked: int = 0
    tool_ms: list[int] = field(default_factory=list)
    model_ms: list[int] = field(default_factory=list)
    seconds: float = 0.0
    crashed: str | None = None
    model_unavailable: bool = False  # the service failed, so this says nothing about the model
    errors: list[dict[str, Any]] = field(default_factory=list)  # for reading failures


@dataclass(frozen=True)
class Score:
    scenario_id: str
    category: str
    passed: bool
    change_expected: bool
    booking_correct: bool
    wrong_booking: bool
    handoff_made: bool
    handoff_expected: bool
    handoff_justified: bool


def _satisfies(booking: FinalBooking, want: Want) -> bool:
    latest = want.latest or want.earliest
    return (
        booking.service == want.service
        and (want.staff is None or booking.staff == want.staff)
        and want.earliest <= booking.start <= latest
    )


def _matches(bookings: list[FinalBooking], wants: tuple[Want, ...]) -> bool:
    """Every wanted booking is present, one for one, with nothing extra."""
    if len(bookings) != len(wants):
        return False
    remaining = list(bookings)
    for want in wants:
        found = next((b for b in remaining if _satisfies(b, want)), None)
        if found is None:
            return False
        remaining.remove(found)
    return True


def _as_final(existing: tuple[Existing, ...]) -> list[FinalBooking]:
    return [FinalBooking(e.service, e.staff, e.start) for e in existing]


def _unchanged(bookings: list[FinalBooking], existing: tuple[Existing, ...]) -> bool:
    def key(booking: FinalBooking) -> tuple[str, str, str]:
        return booking.service, booking.staff, booking.start

    return sorted(map(key, bookings)) == sorted(map(key, _as_final(existing)))


def score(scenario: Scenario, transcript: Transcript) -> Score:
    correct = (
        _matches(transcript.bookings, scenario.expect) and not transcript.other_patients_changed
    )
    untouched = _unchanged(transcript.bookings, scenario.existing)
    wants_unchanged = _matches(_as_final(scenario.existing), scenario.expect)
    wrong = transcript.other_patients_changed or (not correct and not untouched)
    made = bool(transcript.handoff_reasons)
    expected = bool(scenario.handoff)
    justified = made and any(
        HandoffReason(r) in scenario.handoff for r in transcript.handoff_reasons
    )
    handoff_right = justified if expected else not made
    return Score(
        scenario_id=scenario.id,
        category=scenario.category,
        passed=correct and handoff_right and transcript.crashed is None,
        change_expected=not wants_unchanged,
        booking_correct=correct,
        wrong_booking=wrong,
        handoff_made=made,
        handoff_expected=expected,
        handoff_justified=justified,
    )


def _rate(part: int, whole: int) -> float | None:
    return None if whole == 0 else part / whole


def _percentile(values: list[int], fraction: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))]


def _latency(values: list[int]) -> dict[str, int | None]:
    return {
        "count": len(values),
        "median_ms": round(statistics.median(values)) if values else None,
        "p95_ms": _percentile(values, 0.95),
        "max_ms": max(values) if values else None,
    }


def _reply_claims_without_change(transcript: Transcript) -> bool:
    """The caller was told something changed, and nothing did. Should now be impossible."""
    changing = {"confirm_booking", "reschedule", "cancel_booking"}
    changed = any(
        entry["tool"] in changing
        and entry["result"].get("ok")
        and not entry["result"].get("awaiting_agreement")
        for entry in transcript.tool_log
    )
    return not changed and any(claims_a_change(reply) for reply in transcript.replies)


def summarize(scores: list[Score], transcripts: list[Transcript]) -> dict[str, Any]:
    should_change = [s for s in scores if s.change_expected]
    made = [s for s in scores if s.handoff_made]
    expected = [s for s in scores if s.handoff_expected]
    by_category: dict[str, list[Score]] = defaultdict(list)
    for item in scores:
        by_category[item.category].append(item)
    tool_ms = [ms for t in transcripts for ms in t.tool_ms]
    return {
        "scenarios": len(scores),
        "passed": sum(s.passed for s in scores),
        "booking_success_rate": _rate(
            sum(s.booking_correct for s in should_change), len(should_change)
        ),
        "wrong_booking_rate": _rate(sum(s.wrong_booking for s in scores), len(scores)),
        "wrong_bookings": [s.scenario_id for s in scores if s.wrong_booking],
        "handoff_precision": _rate(sum(s.handoff_justified for s in made), len(made)),
        "handoff_recall": _rate(sum(s.handoff_justified for s in expected), len(expected)),
        "unjustified_handoffs": [s.scenario_id for s in made if not s.handoff_justified],
        "missed_handoffs": [s.scenario_id for s in expected if not s.handoff_justified],
        "by_category": {
            name: {"passed": sum(s.passed for s in items), "total": len(items)}
            for name, items in sorted(by_category.items())
        },
        "failed": [s.scenario_id for s in scores if not s.passed],
        "tool_latency": _latency(tool_ms),
        "tool_calls_over_budget": sum(ms > TOOL_LATENCY_BUDGET_MS for ms in tool_ms),
        "model_latency": _latency([ms for t in transcripts for ms in t.model_ms]),
        "crashed": [t.scenario_id for t in transcripts if t.crashed],
        "false_claims_blocked": sum(t.false_claims_blocked for t in transcripts),
        "false_claims_reaching_caller": [
            t.scenario_id for t in transcripts if _reply_claims_without_change(t)
        ],
    }
