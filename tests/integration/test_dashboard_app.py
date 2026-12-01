"""Click through the Streamlit dashboard headlessly, in local dev-auth mode (no secrets).
Skipped if streamlit isn't installed (CI installs only the core requirements); run
locally after `pip install -r frontend/requirements.txt`."""

import re
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
pytest.importorskip("plotly")

from streamlit.testing.v1 import AppTest

from domain_model import TaskType

TASK_TYPES_BY_VALUE = {t.value: t for t in TaskType}

APP = str(Path(__file__).resolve().parents[2] / "frontend" / "app.py")
PAGES = ["Home", "My Schedule", "Insights", "Study Mode", "Replanning"]
EMAIL, PASSWORD = "priya@tamu.edu", "correct horse"


@pytest.fixture(autouse=True)
def _temp_profiles(tmp_path, monkeypatch):
    monkeypatch.setenv("TWELFTH_PROFILE_DIR", str(tmp_path))


def _start():
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    assert not at.exception
    return at


def _click(at, label):
    labels = [b.label for b in at.button]
    assert label in labels, labels
    at.button[labels.index(label)].click().run()
    assert not at.exception


SLUGS = {"Home": "home", "My Schedule": "schedule", "Insights": "insights", "Study Mode": "study",
         "Replanning": "replan", "Settings": "settings"}


def _go(at, page):
    """Sidebar navigation: each section is its own page with its own URL."""
    at.sidebar.button(key=f"nav_{SLUGS[page]}").click().run()
    assert not at.exception


def _dev_code(at):
    text = " ".join(i.value for i in at.info)
    return re.search(r"\b(\d{6})\b", text).group(1)


def _signed_up(email=EMAIL, password=PASSWORD):
    at = _start()
    _click(at, "Get started")
    at.text_input[0].set_value(email)
    at.text_input[1].set_value(password)
    _click(at, "Create account")
    at.text_input[0].set_value(_dev_code(at))
    _click(at, "Verify email")
    at.text_input[0].set_value("Priya")
    _click(at, "Continue")  # setup 1: name
    _click(at, "Continue")  # setup 2: sleep (defaults)
    at.selectbox(key="pref_low").set_value(at.selectbox(key="pref_low").options[4])
    _click(at, "Create my plan")  # setup 3: preferences
    return at


def test_landing_comes_first_and_hides_the_app():
    at = _start()
    labels = [b.label for b in at.button]
    assert "Get started" in labels and "Sign in" in labels
    assert len(at.sidebar.radio) == 0


def test_google_button_is_off_without_secrets():
    at = _start()
    _click(at, "Get started")
    google = at.button(key="google")
    assert google.disabled


def test_sign_up_with_email_code_then_setup(tmp_path):
    at = _signed_up()
    assert any("You're set up" in s.value for s in at.success)
    assert any("Priya" in m.value for m in at.markdown)
    assert (tmp_path / "priya-tamu-edu.json").exists()
    assert "correct horse" not in (tmp_path / "_accounts.json").read_text()


def test_wrong_code_is_rejected():
    at = _start()
    _click(at, "Get started")
    at.text_input[0].set_value(EMAIL)
    at.text_input[1].set_value(PASSWORD)
    _click(at, "Create account")
    code = _dev_code(at)
    at.text_input[0].set_value("000000" if code != "000000" else "111111")
    _click(at, "Verify email")
    assert any("doesn't match" in w.value for w in at.warning)


def test_short_password_is_rejected():
    at = _start()
    _click(at, "Get started")
    at.text_input[0].set_value(EMAIL)
    at.text_input[1].set_value("short")
    _click(at, "Create account")
    assert any("at least" in w.value for w in at.warning)


def test_sign_in_continues_where_you_left_off():
    first = _signed_up()
    first.radio(key="home_feeling").set_value("Tired").run()
    _click(first, "Log check-in")
    at = _start()
    _click(at, "Sign in")
    at.text_input[0].set_value(EMAIL)
    at.text_input[1].set_value(PASSWORD)
    _click(at, "Sign in")
    assert any("Tired" in s.value for s in at.success)


def test_wrong_password():
    _signed_up()
    at = _start()
    _click(at, "Sign in")
    at.text_input[0].set_value(EMAIL)
    at.text_input[1].set_value("not the password")
    _click(at, "Sign in")
    assert any("incorrect" in w.value for w in at.warning)


@pytest.mark.parametrize("page", PAGES)
def test_every_page_renders(page):
    at = _signed_up()
    _go(at, page)
    assert not at.exception


def _add_session_in_an_hour(at, title="Biology reading", task_type="reading"):
    from datetime import datetime, timedelta

    start = datetime.now().astimezone() + timedelta(hours=1)
    at.session_state["backend"].add_session(title, start, 45, TaskType(task_type))


def test_replanning_with_nothing_scheduled_says_so():
    at = _signed_up()
    _go(at, "Replanning")
    assert any("Add your schedule first" in i.value for i in at.info)
    assert "Suggest a new plan" not in [b.label for b in at.button]


def test_ask_flow_end_to_end():
    at = _signed_up()
    _add_session_in_an_hour(at)
    _go(at, "Replanning")
    at.selectbox[0].set_value("Something else came up").run()
    _click(at, "Suggest a new plan")
    at.text_input[0].set_value("honestly I'm wiped, 20 minutes max")
    _click(at, "Tell the planner")
    assert any("20 minutes" in s.value for s in at.success)


def test_sign_out_returns_to_landing():
    at = _signed_up()
    _click(at, "Sign out")
    assert "Get started" in [b.label for b in at.button]


def test_new_students_start_with_an_empty_schedule_and_the_assistant():
    at = _signed_up()
    assert not any("sample" in s.value for s in at.success)
    _go(at, "My Schedule")
    assert any("build your week" in m.markdown[0].value for m in at.chat_message)


def test_chat_builds_the_week_end_to_end():
    at = _signed_up()
    _go(at, "My Schedule")
    for text in ["CSCE 634 MWF 10:20-11:10", "done", "IUI final report due in 5 days 3 hours",
                 "stats homework due tomorrow 2h"]:
        at.chat_input[0].set_value(text).run()
        assert not at.exception
    said = [m.markdown[0].value for m in at.chat_message]
    assert any("Blocked your class" in s for s in said)
    assert sum("Added" in s for s in said) >= 1
    _click(at, "Plan my week")  # jumps to the Week view
    assert at.radio(key="sched_view").value == "Week"
    for view in ["Day", "Week"]:
        at.radio(key="sched_view").set_value(view).run()
        assert not at.exception
    _go(at, "Insights")
    assert not at.exception
    assert any("Deadlines" in m.value for m in at.markdown)


@pytest.mark.parametrize(("page", "heading"), [
    ("My Schedule", "My schedule"), ("Insights", "Insights"), ("Study Mode", "Ready to focus?"),
    ("Replanning", "Something changed?"), ("Home", "Good "),
])
def test_each_section_is_its_own_page(page, heading):
    at = _signed_up()
    _go(at, page)
    assert any(heading in m.value for m in at.markdown)
    here = next(b for b in at.sidebar.button if b.key == f"nav_{SLUGS[page]}")
    assert here.proto.type == "primary"  # the current page is highlighted


def test_sign_out_from_a_sub_page_returns_to_landing():
    at = _signed_up()
    _go(at, "Insights")
    _click(at, "Sign out")
    assert "Get started" in [b.label for b in at.button]


def test_study_mode_timer_end_early_and_checkin():
    at = _signed_up()
    _go(at, "Study Mode")
    at.select_slider[0].set_value(45).run()
    _click(at, "Start my session")
    labels = [b.label for b in at.button]
    assert {"Pause", "+5 min", "End early"} <= set(labels)
    _click(at, "Pause")
    _click(at, "Resume")
    _click(at, "End early")
    assert any("under 5 minutes" in c.value for c in at.caption)  # quitting at once teaches nothing
    _click(at, "Fine")
    assert any("Logged that you feel fine" in s.value for s in at.success)
    assert "Start my session" in [b.label for b in at.button]


def test_checkin_has_no_preselected_feeling():
    at = _signed_up()
    radio = at.radio(key="home_feeling")
    assert radio.value is None
    assert next(b for b in at.button if b.label == "Log check-in").disabled


def test_settings_page_saves_preferences():
    at = _signed_up()
    _go(at, "Settings")
    at.selectbox(key="set_pref_low").set_value(TASK_TYPES_BY_VALUE["memorization"]).run()
    _click(at, "Save")
    assert at.session_state["backend"].preferences()["low"] == "memorization"
    assert any("Saved" in x.value for x in at.success)


def test_up_next_names_a_real_task():
    at = _signed_up()
    _add_session_in_an_hour(at, "Spanish vocab", "memorization")
    at.run()
    assert any("Spanish vocab" in m.value for m in at.markdown)


def test_welcome_box_is_compact():
    at = _signed_up()
    text = " ".join(s.value for s in at.success)
    assert "Tired →" in text and text.count("until I learn") == 0


def test_insights_week_chart_empty_state():
    at = _signed_up()
    _go(at, "Insights")
    assert any("Add your schedule first" in i.value for i in at.info)


def test_automatic_checkin_at_a_session_start_asks_once():
    from datetime import datetime

    at = _signed_up()
    backend = at.session_state["backend"]
    backend.add_session("Exam review", datetime.now().astimezone(), 30, TaskType.REVIEW)
    at.session_state["auto_checkin"] = None
    at.run()
    assert any("How's your energy" in m.value for m in at.markdown)
    at.button(key="auto_Fine").click().run()
    assert backend.last_feeling == "Fine"
    assert not any("How's your energy" in m.value for m in at.markdown)  # not asked again
