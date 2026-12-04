"""deploy/po_demo_deploy.sh with a fake systemctl and journalctl, temp po-demo databases and a temp live dir.
Nothing here touches /opt, systemd or the journal. Run: python -m pytest -q deploy/tests"""
import os
import sqlite3
import subprocess

import pytest

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "po_demo_deploy.sh")

SCHEMA = """
CREATE TABLE ladders(id INTEGER PRIMARY KEY, asset TEXT, direction TEXT, status TEXT, note TEXT);
CREATE TABLE orders(id INTEGER PRIMARY KEY, ladder_id INTEGER, close_utc REAL);
"""

FAKE_SYSTEMCTL = """#!/bin/bash
echo "$@" >> "{log}"
if [ "$1" = restart ]; then
  [ -n "$FAKE_VERIFY_LINE" ] && echo "$FAKE_VERIFY_LINE" >> "{journal}"
fi
exit 0
"""

FAKE_JOURNALCTL = """#!/bin/bash
cat "{journal}" 2>/dev/null
"""


def make_db(path, ladders=()):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    con.execute("PRAGMA journal_mode=WAL")
    for lid, status, note in ladders:
        con.execute("INSERT INTO ladders(id, asset, direction, status, note) VALUES (?, 'EURUSD_otc', 'call', ?, ?)",
                    (lid, status, note))
        con.execute("INSERT INTO orders(ladder_id, close_utc) VALUES (?, 1795900000)", (lid,))
    con.commit()
    con.close()


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "opt" / "po-demo"
    live = root / "po_demo"
    live.mkdir(parents=True)
    (live / "bot.py").write_text("OLD = 1\n")
    (live / "gone.py").write_text("x = 1\n")
    (live / "__pycache__").mkdir()
    (live / "__pycache__" / "bot.cpython-312.pyc").write_text("cache")
    (root / "config.json").write_text('{"settings_source": "file"}\n')
    (root / "venv" / "bin").mkdir(parents=True)
    os.symlink("/usr/bin/python3", root / "venv" / "bin" / "python")
    make_db(str(root / "data" / "po_demo.db"))
    src = tmp_path / "src"
    src.mkdir()
    (src / "bot.py").write_text("NEW = 2\n")
    (src / "store.py").write_text("S = 3\n")
    (src / "tests").mkdir()
    (src / "tests" / "test_x.py").write_text("t = 1\n")
    for d in (".venv/bin", ".pytest_cache", ".ruff_cache"):
        (src / d).mkdir(parents=True)
    (src / ".venv" / "bin" / "python").write_text("venv\n")
    fake = tmp_path / "fake"
    fake.mkdir()
    log, journal = tmp_path / "systemctl.log", tmp_path / "journal.txt"
    for name, body in (("systemctl", FAKE_SYSTEMCTL), ("journalctl", FAKE_JOURNALCTL)):
        p = fake / name
        p.write_text(body.format(log=log, journal=journal))
        p.chmod(0o755)
    e = dict(os.environ, PO_ROOT=str(root), SRC=str(src), BACKUP_ROOT=str(tmp_path / "backups"),
             SYSTEMCTL=str(fake / "systemctl"), JOURNALCTL=str(fake / "journalctl"), POLL_S="0.2", VERIFY_S="3",
             FAKE_VERIFY_LINE="connected to demo-api-eu.po.market, demo verified, balance 9876.50")
    return {"env": e, "root": root, "live": live, "src": src, "log": log, "journal": journal,
            "backups": tmp_path / "backups"}


def run(env, *args, timeout=60):
    return subprocess.run(["bash", SCRIPT, *args], env=env["env"], capture_output=True, text=True, timeout=timeout,
                          check=False)


def calls(env):
    return env["log"].read_text().split("\n") if env["log"].exists() else []


def test_syntax_check_of_the_script():
    assert subprocess.run(["bash", "-n", SCRIPT], check=False).returncode == 0


def test_dry_run_changes_nothing(env):
    r = run(env, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "bot.py" in r.stdout and "dry run: nothing was changed" in r.stdout
    assert "test_x.py" not in r.stdout
    assert (env["live"] / "bot.py").read_text() == "OLD = 1\n" and (env["live"] / "gone.py").exists()
    assert not env["backups"].exists() and calls(env) == []


def test_deploys_with_backup_excludes_and_verifies(env):
    r = run(env)
    assert r.returncode == 0, r.stdout + r.stderr
    live = env["live"]
    assert (live / "bot.py").read_text() == "NEW = 2\n" and (live / "store.py").exists()
    assert not (live / "gone.py").exists() and not (live / "tests").exists()
    assert not any((live / d).exists() for d in (".venv", ".pytest_cache", ".ruff_cache"))  # test envs never copied
    assert (live / "__pycache__" / "bot.cpython-312.pyc").exists()           # excluded, left alone
    bk = next(iter(env["backups"].iterdir()))
    assert (bk / "po_demo" / "bot.py").read_text() == "OLD = 1\n" and (bk / "config.json").exists()
    con = sqlite3.connect(bk / "data" / "po_demo.db")
    assert con.execute("SELECT count(*) FROM ladders").fetchone()[0] == 0
    assert calls(env)[:2] == ["restart po-demo", "is-active --quiet po-demo"]
    assert "demo verified" in r.stdout


def test_nothing_to_deploy_does_not_restart(env):
    assert run(env).returncode == 0
    env["log"].unlink()
    r = run(env)
    assert r.returncode == 0 and "nothing to deploy" in r.stdout and calls(env) == []


def test_waits_for_a_running_ladder_to_finish(env):
    db = str(env["root"] / "data" / "po_demo.db")
    os.unlink(db)
    make_db(db, [(7, "running", None), (8, "scheduled", None)])
    p = subprocess.Popen(["bash", SCRIPT, "--max-wait", "60"], env=env["env"], stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True)
    out = []
    for line in p.stdout:
        out.append(line)
        if "waiting: running 1, scheduled 1" in line:
            assert calls(env) == []                                  # nothing restarted while it waits
            con = sqlite3.connect(db)
            con.execute("UPDATE ladders SET status='won'")
            con.commit()
            con.close()
    assert p.wait(timeout=60) == 0, "".join(out)
    assert any("waiting: running 1, scheduled 1" in x for x in out) and calls(env)[0] == "restart po-demo"


def test_held_ladder_blocks_with_a_clear_message_and_nothing_changes(env):
    db = str(env["root"] / "data" / "po_demo.db")
    os.unlink(db)
    make_db(db, [(9, "running", "holding at level 3: payout 62% < 70%")])
    r = run(env, "--max-wait", "1")
    assert r.returncode == 2
    assert "holding" in r.stdout and "24 h" in r.stdout and "ladder 9 EURUSD_otc call" in r.stdout
    assert "GAVE UP" in r.stdout and "Nothing was deployed or restarted" in r.stdout
    assert (env["live"] / "bot.py").read_text() == "OLD = 1\n" and calls(env) == []


def test_supervisor_account_database_counts_too(env):
    make_db(str(env["root"] / "data" / "accounts" / "2" / "po_demo.db"), [(1, "scheduled", None)])
    r = run(env, "--max-wait", "1")
    assert r.returncode == 2 and "scheduled 1" in r.stdout and calls(env) == []


def test_not_verified_prints_rollback(env):
    env["env"]["FAKE_VERIFY_LINE"] = ""
    r = run(env)
    assert r.returncode == 3
    assert "no 'demo verified'" in r.stdout and "rollback" in r.stdout and "rsync -a --delete" in r.stdout


def test_halt_in_the_log_is_reported(env):
    env["env"]["FAKE_VERIFY_LINE"] = "demo guard: HALT written, real account sign"
    r = run(env)
    assert r.returncode == 3 and "HALT" in r.stdout


def test_code_that_does_not_compile_is_refused_before_any_change(env):
    (env["src"] / "bot.py").write_text("def broken(:\n")
    r = run(env)
    assert r.returncode == 1 and "does not compile" in r.stderr
    assert (env["live"] / "bot.py").read_text() == "OLD = 1\n" and not env["backups"].exists()


def test_bad_option_is_refused(env):
    assert run(env, "--max-wait", "soon").returncode == 1
    assert run(env, "--force").returncode == 1
