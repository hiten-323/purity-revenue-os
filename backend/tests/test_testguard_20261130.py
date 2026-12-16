"""30 Nov 2026 (Hiten "pause, fix, resume"): tests and verification scripts never write the
live email counter / pace / server-sends / box-ledger / sender-guard files.
Subprocesses run WITHOUT pytest loaded, like the 28 Nov /tmp/srv_t_sender.py harness."""
import json, os, subprocess, sys, tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
LIVE_COUNT = "/opt/purity-revenue-os/email_daily_count.json"


def _run(code, **env):
    e = {k: v for k, v in os.environ.items()
         if k not in ("PYTEST_CURRENT_TEST", "PURITY_TEST_MODE", "DATABASE_URL", "EMAIL_DAILY_STATE_FILE",
                      "EMAIL_PACE_STATE_FILE", "EMAIL_SERVER_SENDS_FILE", "EMAIL_BOX_LEDGER_FILE",
                      "SENDER_GUARD_FILE")}
    e.update(env); e["PYTHONPATH"] = str(BACKEND)
    out = subprocess.run([sys.executable, "-c", code], env=e, cwd=str(BACKEND),
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


PROBE = ("import json; from app.services import human_pace as h; "
         "print(json.dumps({'tm': h._test_mode(), 'daily': h._daily_file(), 'pace': h._pace_file(), "
         "'srv': h._server_sends_file(), 'box': h._box_ledger()}))")


def test_temp_db_script_is_test_mode():
    db = os.path.join(tempfile.mkdtemp(), "x.db")
    r = _run(PROBE, DATABASE_URL=f"sqlite:///{db}")
    assert r["tm"] is True
    assert os.path.realpath(r["daily"]) != os.path.realpath(LIVE_COUNT)
    assert r["pace"] == "" and r["srv"] == "" and r["box"] == ""


def test_explicit_test_mode_flag():
    r = _run(PROBE, PURITY_TEST_MODE="1")
    assert r["tm"] is True and os.path.realpath(r["daily"]) != os.path.realpath(LIVE_COUNT)
    assert r["srv"] == "" and r["box"] == ""


def test_live_path_env_is_refused_in_test_mode():
    db = os.path.join(tempfile.mkdtemp(), "x.db")
    r = _run(PROBE, DATABASE_URL=f"sqlite:///{db}", EMAIL_DAILY_STATE_FILE=LIVE_COUNT,
             EMAIL_SERVER_SENDS_FILE=str(BACKEND / "data" / "server_email_sends.jsonl"))
    assert os.path.realpath(r["daily"]) != os.path.realpath(LIVE_COUNT)
    assert r["srv"] == ""


def test_production_paths_unchanged():
    # DATABASE_URL unset (purity-worker) and = live DB (purity-api): live files, no test mode.
    r = _run(PROBE)
    assert r["tm"] is False and r["daily"] == LIVE_COUNT and r["srv"] and r["box"]
    live_db = str(BACKEND / "purity_beans.db")
    r = _run(PROBE, DATABASE_URL=f"sqlite:///{live_db}")
    assert r["tm"] is False and r["daily"] == LIVE_COUNT


def test_record_daily_sent_in_script_does_not_touch_live_counter():
    before = (os.path.getmtime(LIVE_COUNT) if os.path.exists(LIVE_COUNT) else None)
    db = os.path.join(tempfile.mkdtemp(), "x.db")
    r = _run("import json; from app.services import human_pace as h; h.record_daily_sent(); "
             "print(json.dumps({'f': h._daily_file()}))", DATABASE_URL=f"sqlite:///{db}")
    assert os.path.realpath(r["f"]) != os.path.realpath(LIVE_COUNT)
    after = (os.path.getmtime(LIVE_COUNT) if os.path.exists(LIVE_COUNT) else None)
    assert before == after


def test_pytest_process_is_test_mode_and_guard_is_temp():
    from app.services import human_pace as h
    assert h._test_mode() is True
    assert os.path.realpath(h._daily_file()) != os.path.realpath(LIVE_COUNT)
    g = os.environ.get("SENDER_GUARD_FILE", "")
    assert g and "/opt/purity-revenue-os/data/" not in g
