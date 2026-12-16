"""Safety and export contract checks; does not convert the evaluation PDFs."""

import importlib.util
import json
import signal
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("eval20_runner", ROOT / "scripts/run.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def test_disk_pressure_terminates_owned_group():
    p = Mock(pid=123, returncode=-15)
    p.poll.return_value = None
    with (
        patch.object(runner.shutil, "disk_usage", return_value=Mock(free=0)),
        patch.object(runner.os, "killpg") as kill,
    ):
        assert runner.supervised_wait(p) == ("resource_stopped", -15)
        kill.assert_called_once_with(123, signal.SIGTERM)
        p.wait.assert_called_once_with(timeout=20)


def test_deadline_is_3600_seconds():
    p = Mock(pid=123, returncode=-15)
    p.poll.return_value = None
    with (
        patch.object(runner.time, "monotonic", side_effect=[10, 3610]),
        patch.object(runner.os, "killpg") as kill,
    ):
        assert runner.supervised_wait(p) == ("timeout", -15)
        kill.assert_called_once_with(123, signal.SIGTERM)


def test_unresponsive_process_gets_killed():
    p = Mock(pid=123, returncode=-9)
    p.poll.return_value = None
    p.wait.side_effect = [runner.subprocess.TimeoutExpired("test", 20), -9]
    with (
        patch.object(runner.shutil, "disk_usage", return_value=Mock(free=0)),
        patch.object(runner.os, "killpg") as kill,
    ):
        assert runner.supervised_wait(p)[0] == "resource_stopped"
        assert [c.args[1] for c in kill.call_args_list] == [signal.SIGTERM, signal.SIGKILL]


def test_marker_metadata_alone_is_not_valid_output(tmp_path):
    (tmp_path / "output").mkdir()
    (tmp_path / "worker-result.json").write_text('{"status":"completed"}')
    (tmp_path / "output/a_meta.json").write_text("{}")
    with pytest.raises(AssertionError):
        runner.validate(tmp_path, "M0", "json", 1)


def test_truncated_page_package_rejected(tmp_path):
    (tmp_path / "native").mkdir()
    (tmp_path / "worker-result.json").write_text('{"status":"completed"}')
    (tmp_path / "native/article.json").write_text('{"page_count":2,"pages":[{}]}')
    with pytest.raises(AssertionError):
        runner.validate(tmp_path, "P0", "json", 2)


def test_main_round_rejects_unfinished_preparation(monkeypatch):
    monkeypatch.setattr(runner.sys, "argv", ["run.py", "--run-id", "must-not-start"])
    with (
        patch.object(runner.shutil, "disk_usage", return_value=Mock(free=30_000_000_000)),
        patch.object(runner, "verify_lock", return_value={}),
        patch.object(runner, "read", return_value={"technical_preparation_passed": False}),
        patch.object(runner.Path, "mkdir") as mkdir,
    ):
        with pytest.raises(AssertionError):
            runner.main()
        mkdir.assert_not_called()


def test_all_model_tests_require_disk_reserve(monkeypatch):
    monkeypatch.setattr(runner.sys, "argv", ["run.py", "--smoke", "--run-id", "must-not-start"])
    with (
        patch.object(runner.shutil, "disk_usage", return_value=Mock(free=1_000_000_000)),
        patch.object(runner, "verify_lock") as verify,
    ):
        with pytest.raises(AssertionError, match="15 GB"):
            runner.main()
        verify.assert_not_called()


def test_new_run_id_cannot_repeat_primary_attempt(tmp_path):
    folder = tmp_path / "runs/eval20/old-main"
    folder.mkdir(parents=True)
    (folder / "plan.json").write_text('{"smoke":false}')
    with pytest.raises(RuntimeError, match="main attempt already exists"):
        runner.ensure_no_previous_main_attempt(tmp_path)


def test_synthetic_attempt_does_not_consume_main_attempt(tmp_path):
    folder = tmp_path / "runs/eval20/old-smoke"
    folder.mkdir(parents=True)
    (folder / "plan.json").write_text('{"smoke":true}')
    runner.ensure_no_previous_main_attempt(tmp_path)
