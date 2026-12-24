"""An old viewer setting is answered with one sentence that says where it went."""

import json

import pytest
import yaml

from pokegent import cli
from pokegent.app import config_from_mapping
from pokegent.server import ExternalDecider
from pokegent.supervisor import Settings


def refusal(capsys, argv):
    with pytest.raises(SystemExit) as stopped:
        cli.main(argv)
    assert stopped.value.code == 2
    return capsys.readouterr().err


@pytest.mark.parametrize("flag", [
    ["--viewer-port", "19700"], ["--viewer-static", "web"], ["--viewer-public-only"],
    ["--viewer-linger", "3"], ["--stream-port=19700"], ["--dashboard-port", "19701"],
])
def test_an_old_run_flag(capsys, flag):
    error = refusal(capsys, ["run", "--decider", "first", *flag])
    assert error.startswith(f"ERROR: {flag[0].split('=')[0]}: the dashboard and the stream were")
    assert "agent bridge" in error and error.count("\n") == 1


@pytest.mark.parametrize("argv,gone", [
    (["play", "--dashboard-port", "19701"], "dashboard"),
    (["status", "--viewer-port", "19750"], "dashboard"),
    (["ledger", "ingest", "--save", "a", "--run-dir", ".", "--viewer-port", "19700"], "journal"),
    (["ledger", "ingest", "--save", "a", "--run-dir", ".", "--telemetry-file", "t"], "journal"),
])
def test_an_old_flag_of_the_other_commands(capsys, argv, gone):
    error = refusal(capsys, argv)
    assert "removed" in error and gone in error and error.count("\n") == 1


@pytest.mark.parametrize("section", ["viewer", "stream", "dashboard"])
@pytest.mark.parametrize("extra", [{}, {"decider": "first"}])  # run config and user config
def test_an_old_config_section(tmp_path, capsys, monkeypatch, section, extra):
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "old.yaml"
    config.write_text(yaml.safe_dump({section: {"port": 19700}, **extra}))
    error = refusal(capsys, ["run", "--new-game", "--config", str(config),
                             "--out", str(tmp_path / "out")])
    assert error.count("\n") == 1
    assert error.startswith(f"ERROR: config section {section}: the dashboard and the stream were")


def test_the_old_port_of_the_supervisor(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVE_HOME", str(tmp_path))
    monkeypatch.setenv("PORT", "19701")
    with pytest.raises(ValueError, match="PORT: the dashboard and the stream were removed"):
        Settings.from_env()
    monkeypatch.setenv("PORT", "0")  # never started a viewer
    assert Settings.from_env().home == tmp_path.resolve()


def test_realtime_is_a_setting_of_the_emulator():
    assert config_from_mapping({}).realtime is False
    assert config_from_mapping({"emulator": {"realtime": True}}).realtime is True


def test_status_reads_the_bridge_and_falls_back_to_the_files(tmp_path, capsys):
    bridge = ExternalDecider(port=0)
    bridge._briefing = {"location": "Synthetic Town", "team": [{"species": "Synthetic"}]}
    argv = ["status", "--live-home", str(tmp_path), "--port", str(bridge.port)]

    def status():
        with pytest.raises(SystemExit) as done:
            cli.main(argv)
        assert done.value.code == 0
        return json.loads(capsys.readouterr().out)

    try:
        live = status()
        assert (live["source"], live["where"]) == ("bridge", {"map": "Synthetic Town"})
        assert live["party"] == [{"species": "Synthetic"}]
        assert live["progress"]["run"]["status"] == "running"
    finally:
        bridge.close()
    assert status()["source"] == "files"
