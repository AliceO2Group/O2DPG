from o2dpg_runner import cli


def test_x86_model_and_count(tmp_path):
    f = tmp_path / "cpuinfo"
    f.write_text("".join(f"processor\t: {i}\nvendor_id\t: AuthenticAMD\nmodel name\t: AMD EPYC 7742 64-Core Processor\n\n"
                         for i in range(4)))
    assert cli.cpuinfo(str(f)) == {"model": "AMD EPYC 7742 64-Core Processor", "processors": 4}


def test_aarch64_has_implementer_and_part(tmp_path):
    f = tmp_path / "cpuinfo"
    f.write_text("".join(f"processor\t: {i}\nBogoMIPS\t: 48.00\nCPU implementer\t: 0x41\nCPU part\t: 0xd0c\n\n"
                         for i in range(2)))
    assert cli.cpuinfo(str(f)) == {"model": "implementer 0x41 part 0xd0c", "processors": 2}


def test_missing_file_gives_nothing(tmp_path):
    assert cli.cpuinfo(str(tmp_path / "none")) == {}


def test_metric_log_meta_carries_cpuinfo(tmp_path, monkeypatch):
    import json
    wf = tmp_path / "wf.json"
    wf.write_text(json.dumps({"stages": [{"name": "a", "cmd": "true", "needs": [], "timeframe": -1,
                                          "labels": [], "cwd": ".", "resources": {"cpu": 1, "mem": 100}}]}))
    met = tmp_path / "met.log"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "cpuinfo", lambda: {"model": "M", "processors": 3})
    cli.main(["-f", str(wf), "-tt", "a", "--metric-logfile", str(met), "--action-logfile", str(tmp_path / "act.log")])
    assert "'cpuinfo': {'model': 'M', 'processors': 3}" in met.read_text().splitlines()[0]
