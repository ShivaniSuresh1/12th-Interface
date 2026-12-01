"""Dashboard API (Phase 3, step 8): UI words -> planner calls, schedule kept in sync."""

from datetime import datetime, time, timedelta, timezone

import pytest

from domain_model import TaskType
from integration.assistant import TodoTask
from integration.dashboard import DISRUPTIONS, FEELINGS, DashboardSession, energy_label
from integration.evaluation.simulate import frozen_clock
from integration.storage import ProfileStore, student_id_for

CST = timezone(timedelta(hours=-6))
NOW = datetime(2026, 11, 25, 14, 0, tzinfo=CST)  # a Wednesday afternoon


@pytest.fixture
def session():
    with frozen_clock(NOW):
        yield DashboardSession(student_id="t", sleep_hours=7.5, clock=lambda: NOW)


def test_plan_comes_from_the_real_modules(session):
    plan = session.plan()
    assert 0 <= plan["energy_pct"] <= 100
    assert plan["energy_label"] == energy_label(plan["energy_level"])
    assert plan["task_label"] == TaskType(plan["task_type"]).label
    assert plan["why"].startswith("because")
    assert "sleep" in plan["energy_source"]


def test_less_sleep_means_less_energy(session):
    rested = session.plan()["energy_level"]
    session.set_sleep(4)
    assert session.plan()["energy_level"] < rested
    assert sum(e["kind"] == "sleep" for e in session.events) == 1


@pytest.mark.parametrize("feeling", list(FEELINGS))
def test_checkin_corrects_energy(session, feeling):
    session.checkin(feeling)
    plan = session.plan()
    assert "check-in" in plan["energy_source"]
    assert session.last_feeling == feeling
    assert len(session.checkin_history()) == 1


def test_tired_checkin_lowers_energy(session):
    before = session.plan()["energy_level"]
    session.checkin("Tired")
    assert session.plan()["energy_level"] < before


def test_demo_schedule_has_past_current_and_upcoming_sessions(session):
    statuses = {item["status"] for item in session.schedule_items()}
    assert {"Missed", "Upcoming"} <= statuses
    assert all(item["duration"].endswith(" min") for item in session.schedule_items())


def test_add_and_complete_a_session(session):
    sid = session.add_session("Database assignment", NOW + timedelta(hours=5), 30, TaskType.PROBLEM_SET)
    session.mark_completed(sid)
    item = next(i for i in session.schedule_items() if i["session_id"] == sid)
    assert item["status"] == "Completed"
    assert item["task_type"] == TaskType.PROBLEM_SET.label


class _Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def tick(self, minutes):
        self.now += timedelta(minutes=minutes)


def _timed_session():
    clock = _Clock(NOW)
    with frozen_clock(NOW):
        return DashboardSession(student_id="t", sleep_hours=7.5, clock=clock), clock


def test_finishing_a_task_is_learned():
    session, clock = _timed_session()
    level = session.plan()["energy_level"]
    with frozen_clock(NOW):
        for _ in range(6):
            session.start_task(TaskType.MEMORIZATION.value, minutes=25)
            assert session.active_task == TaskType.MEMORIZATION.value
            clock.tick(25)
            session.finish_task()
        task, why = session.plan()["task_type"], session.plan()["why"]
    assert task == TaskType.MEMORIZATION.value, (level, why)
    assert session.active_task is None


def test_quitting_early_teaches_nothing():
    session, clock = _timed_session()
    with frozen_clock(NOW):
        before = session.planner.task_mapping.to_dict()
        session.start_task(TaskType.MEMORIZATION.value, minutes=25)
        assert session.planner.task_mapping.to_dict() == before  # Start alone isn't a choice
        clock.tick(2)
        session.finish_task()
        assert session.planner.task_mapping.to_dict() == before


def test_timer_counts_down_pauses_and_extends():
    session, clock = _timed_session()
    with frozen_clock(NOW):
        session.start_task(TaskType.READING.value, minutes=25)
        clock.tick(10)
        assert session.timer()["remaining_s"] == 15 * 60
        session.pause_task()
        clock.tick(30)  # paused time doesn't count
        t = session.timer()
        assert t["paused"] and t["remaining_s"] == 15 * 60
        session.resume_task()
        session.extend_task(5)
        clock.tick(19)
        assert session.timer()["remaining_s"] == 60 and not session.timer()["done"]
        clock.tick(1)
        assert session.timer()["done"]


def test_end_of_session_checkin_is_logged():
    session, clock = _timed_session()
    with frozen_clock(NOW):
        session.start_task(TaskType.READING.value, minutes=25)
        clock.tick(25)
        session.finish_task(feeling="Tired")
    assert session.last_feeling == "Tired"
    assert len(session.checkin_history()) == 1


def test_mark_done_is_learned_once(session):
    sid = session.add_session("Flashcards", NOW + timedelta(hours=2), 30, TaskType.MEMORIZATION)
    with frozen_clock(NOW):
        assert session.plan()["learned_pct"] == 0
        session.mark_completed(sid)
        after = session.plan()["learned_pct"]
        session.mark_completed(sid)  # second click: no double counting
        assert session.plan()["learned_pct"] == after > 0
        assert "based on your own choices" in session.plan()["learning"]


def test_accepting_a_replan_updates_the_schedule(session):
    proposal = session.disrupt("Meeting ran late")
    change = proposal.proposed_change
    assert change["action"] in {"move", "shorten", "defer"}

    def slot(sid):
        item = next(i for i in session.schedule_items() if i["session_id"] == sid)
        return item["time"], item["duration"]

    before = slot(change["session_id"])
    message = session.respond(proposal, "accept")
    assert "updated" in message
    assert slot(change["session_id"]) != before


def test_rejecting_keeps_the_schedule(session):
    proposal = session.disrupt("I am feeling tired")
    before = session.schedule_items()
    assert "original plan" in session.respond(proposal, "reject")
    assert session.schedule_items() == before


def test_something_else_gets_the_interactive_ask_flow(session):
    proposal = session.disrupt("Something else came up")
    assert session.is_ask(proposal)
    nxt = session._next_open_session()
    message = session.answer_ask(proposal, "honestly I'm wiped, 20 minutes max")
    assert "20 minutes" in message
    assert nxt["end"] - nxt["start"] == timedelta(minutes=20)


def test_never_mind_changes_nothing(session):
    proposal = session.disrupt("Something else came up")
    before = session.schedule_items()
    session.answer_ask(proposal, "never mind")
    assert session.schedule_items() == before


def test_every_ui_disruption_gets_a_proposal(session):
    for choice in DISRUPTIONS:
        proposal = session.disrupt(choice)
        assert proposal.message
        assert proposal.proposed_change["action"] in {"move", "shorten", "defer", "ask"}


def test_energy_curve_covers_the_day(session):
    curve = session.energy_curve()
    assert len(curve) == 15
    assert all(0 <= pct <= 100 for _t, pct in curve)


# -- onboarding + saving (Phase 3, step 9) ----------------------------------------

def _new_student(**prefs):
    with frozen_clock(NOW):
        return DashboardSession.onboard(
            student_id="priya",
            name="Priya",
            typical_sleep_hours=6.0,
            typical_wake_time=time(8, 0),
            task_preferences={"low": None, "medium": None, "high": None, **prefs},
            clock=lambda: NOW,
        )


def test_onboarding_uses_both_surveys():
    s = _new_student(low=TaskType.MEMORIZATION)
    assert s.name == "Priya"
    assert s.planner.profile.sleep_hours == 6.0
    sleep = [e for e in s.events if e["kind"] == "sleep"]
    assert len(sleep) == 1 and sleep[0]["end"].hour == 8
    lines = s.starting_suggestions()
    assert len(lines) == 3
    assert "memorization" in lines[0] and "you said" in lines[0]
    assert s.schedule_items() == []  # a real student starts from scratch, no sample day
    assert s.chat_log[0]["role"] == "assistant"  # the schedule assistant says hi


def test_no_preference_keeps_the_default_rule():
    lines = _new_student().starting_suggestions()
    assert all("default" in line for line in lines)


def test_save_and_load_round_trip(tmp_path):
    s = _new_student(high=TaskType.READING)
    with frozen_clock(NOW):
        s.checkin("Tired")
        s.start_task(TaskType.REVIEW.value, minutes=45)
        s.chat("CSCE 634 MWF 10:20-11:10")
        s.chat("done")
        s.chat("stats homework due Monday 2h")
        s.chat("plan my week")
        first = s.add_session("Database assignment", NOW + timedelta(hours=1), 30, TaskType.PROBLEM_SET)
        s.mark_completed(first)
        before = s.plan()

        store = ProfileStore(tmp_path)
        store.save(s)
        assert store.students() == [("priya", "Priya")]
        loaded = store.load("priya", clock=lambda: NOW)
        after = loaded.plan()

    assert loaded.name == "Priya"
    assert after["energy_pct"] == before["energy_pct"]
    assert after["task_type"] == before["task_type"] and after["why"] == before["why"]
    assert loaded.schedule_items() == s.schedule_items()
    assert loaded.week() == s.week()
    assert [c.title for c in loaded.classes] == ["CSCE 634"]
    assert [t.title for t in loaded.todo] == ["Stats homework"]
    assert loaded.chat_log == s.chat_log and loaded.chat_stage == "planned"
    assert loaded.active_task == TaskType.REVIEW.value
    assert loaded.timer() == s.timer() and loaded.timer()["minutes"] == 45
    assert loaded.last_feeling == "Tired"
    assert len(loaded.checkin_history()) == 1


def test_classes_repeat_into_a_new_week_without_sample_sessions(tmp_path):
    store = ProfileStore(tmp_path)
    s = _new_student()
    with frozen_clock(NOW):
        s.chat("CSCE 634 MWF 10:20-11:10")
    store.save(s)
    next_week = NOW + timedelta(days=7)
    with frozen_clock(next_week):
        loaded = store.load("priya", clock=lambda: next_week)
        friday = loaded.day_blocks((next_week + timedelta(days=2)).date())
    assert loaded.schedule_items() == []
    assert [(b["title"], b["kind"], b["start"].strftime("%H:%M")) for b in friday] == [
        ("CSCE 634", "class", "10:20")
    ]
    assert loaded.planner.task_mapping.to_dict() == _new_student().planner.task_mapping.to_dict()


def test_student_ids_from_names():
    assert student_id_for("Priya S.") == "priya-s"
    with pytest.raises(ValueError):
        student_id_for("  !! ")


def test_unreadable_profile_files_are_skipped(tmp_path):
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    assert ProfileStore(tmp_path).students() == []


# -- energy curve late at night (Vyshnavi's review of #22) ------------------------

def _curve_at(now, sleep=7.5):
    with frozen_clock(now):
        s = DashboardSession(student_id="t", sleep_hours=sleep, clock=lambda: now, sample_day=False)
        return dict(s.energy_curve()), s


def test_curve_after_midnight_matches_the_afternoon_curve():
    """Opening the app at 1 AM used to plan today from yesterday's wake-up (~30-46% all day)."""
    day, _ = _curve_at(NOW)
    night, s = _curve_at(NOW.replace(hour=1))
    assert night == day
    assert night["9:00 AM"] >= 70
    with frozen_clock(NOW.replace(hour=1)):
        assert s.insights()["peak_start"] in ("8:00 AM", "9:00 AM", "10:00 AM")
        assert s.plan()["energy_pct"] < 50  # right now, still up at 1 AM: tired is correct


def test_returning_on_a_later_day_starts_from_last_night(tmp_path):
    with frozen_clock(NOW):
        s = DashboardSession(student_id="t", sleep_hours=7.5, clock=lambda: NOW, sample_day=False)
        data = s.to_dict()
    later = NOW + timedelta(days=3)
    with frozen_clock(later):
        back = DashboardSession.from_dict(data, clock=lambda: later)
        fresh = DashboardSession(student_id="t", sleep_hours=7.5, clock=lambda: later, sample_day=False)
        assert back.plan()["energy_pct"] == fresh.plan()["energy_pct"]


# -- section 3 of Vyshnavi's review: features that were built but unused ---------

def test_missed_session_gets_a_new_time(session):
    missed = session.missed_sessions()
    assert [e["title"] for e in missed] == ["Biology reading"]  # 12:00 sample session
    sid = missed[0]["session_id"]
    with frozen_clock(NOW):
        proposal = session.replan_missed(sid)
        assert proposal.proposed_change["action"] == "defer"
        assert proposal.proposed_change["session_id"] == sid
        assert "Biology reading" in proposal.message
        session.respond(proposal, "accept")
    moved = session._event(sid)
    assert moved["start"] > NOW and not session.missed_sessions()


def test_replan_targets_the_clicked_session_not_the_latest(session):
    early = session.add_session("Morning flashcards", NOW - timedelta(hours=5), 30, TaskType.MEMORIZATION)
    with frozen_clock(NOW):
        proposal = session.replan_missed(early)
    assert proposal.proposed_change["session_id"] == early


def test_automatic_checkin_fires_once_at_a_boundary(session):
    start = next(e for e in session.events if e["title"] == "Data structures problem set")["start"]
    at = {"now": start}
    session.clock = lambda: at["now"]
    with frozen_clock(start):
        due = session.due_checkin()
        assert due and due["boundary_type"] == "start"
        assert "How's your energy" in due["message"]
        assert session.due_checkin() is None  # same boundary: only once
    at["now"] = start + timedelta(minutes=30)  # mid-session: not a boundary
    with frozen_clock(at["now"]):
        assert session.due_checkin() is None


def test_checkin_marks_survive_saving(session):
    start = next(e for e in session.events if e["title"] == "Data structures problem set")["start"]
    session.clock = lambda: start
    with frozen_clock(start):
        assert session.due_checkin()
        back = DashboardSession.from_dict(session.to_dict(), clock=lambda: start)
        assert back.due_checkin() is None


def test_up_next_picks_a_real_task_by_difficulty():
    with frozen_clock(NOW):
        s = DashboardSession(student_id="t", sleep_hours=7.5, clock=lambda: NOW, sample_day=False)
        assert s.plan()["next_task"] is None  # no list yet
        tomorrow = NOW.date() + timedelta(days=1)
        s.add_todo(TodoTask("a", "Stats problem set", "problem_set", 60, tomorrow, difficulty=5))
        s.add_todo(TodoTask("b", "Algorithms problem set", "problem_set", 60, tomorrow, difficulty=3))
        nxt = s.plan()["next_task"]
    level = s.plan()["energy_level"]
    assert nxt["task_type"] == "problem_set"
    # recommend_task prefers the difficulty closest to what this energy can handle
    best = min((5, 3), key=lambda d: abs(d - (1 + 4 * level)))
    assert nxt["difficulty"] == best and nxt["why"]


def test_difficulty_can_be_set_and_is_saved():
    with frozen_clock(NOW):
        s = DashboardSession(student_id="t", sleep_hours=7.5, clock=lambda: NOW, sample_day=False)
        sid = s.add_session("Exam prep", NOW + timedelta(hours=1), 45, TaskType.REVIEW, difficulty=4)
        s.add_todo(TodoTask("a", "Essay", "reading", 60, NOW.date() + timedelta(days=2)))
        s.set_task_difficulty("a", 2)
        back = DashboardSession.from_dict(s.to_dict(), clock=lambda: NOW)
    assert back._event(sid)["difficulty"] == 4
    assert back.todo[0].difficulty == 2
    with pytest.raises(ValueError):
        s.set_task_difficulty("a", 9)


def test_settings_change_wake_sleep_and_preferences(session):
    with frozen_clock(NOW):
        session.planner.task_mapping.record_choice(0.2, TaskType.MEMORIZATION)
        learned = session.planner.task_mapping.choice_counts("low")
        session.update_settings(wake_time=time(9, 0), typical_sleep_hours=6.0,
                                task_preferences={"low": "review", "medium": None, "high": "problem_set"})
    assert session.wake_time == time(9, 0) and session.sleep_hours == 6.0
    assert session.preferences() == {"low": "review", "medium": None, "high": "problem_set"}
    assert session.planner.task_mapping.choice_counts("low") == learned  # learning kept


def test_compact_starting_picks():
    with frozen_clock(NOW):
        s = DashboardSession.onboard("t", "Priya", 7.5, time(7, 30), {"low": "memorization"}, clock=lambda: NOW)
    assert s.starting_picks() == [("Tired", "Memorization"), ("So-so", "Review"), ("Energized", "Problem sets")]


def test_energy_hint_for_a_new_session(session):
    with frozen_clock(NOW):
        hint = session.energy_hint(NOW.replace(hour=9))
    assert hint.startswith("At 09:00 you're usually around") and "best" in hint
