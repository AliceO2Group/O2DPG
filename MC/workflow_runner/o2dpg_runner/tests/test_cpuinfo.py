import json

from o2dpg_runner import cli

X86 = ("processor\t: {i}\nvendor_id\t: AuthenticAMD\ncpu family\t: 23\nmodel\t\t: 49\n"
       "model name\t: AMD EPYC 7742 64-Core Processor\nflags\t\t: fpu sse4_2 avx avx2 fma\n\n")


def test_x86_model_family_flags_and_count(tmp_path):
    f = tmp_path / "cpuinfo"
    f.write_text("".join(X86.format(i=i) for i in range(4)))
    assert cli.cpuinfo(str(f)) == {"model": "AMD EPYC 7742 64-Core Processor", "family": "23",
                                   "model_number": "49", "flags": ["avx2"], "processors": 4}


def test_aarch64_has_implementer_and_part(tmp_path):
    f = tmp_path / "cpuinfo"
    f.write_text("".join(f"processor\t: {i}\nFeatures\t: fp asimd sve sve2\nCPU implementer\t: 0x41\n"
                         f"CPU architecture: 8\nCPU variant\t: 0x0\nCPU part\t: 0xd4f\nCPU revision\t: 1\n\n"
                         for i in range(2)))
    assert cli.cpuinfo(str(f)) == {"model": None, "family": None, "model_number": None,
                                   "flags": ["sve", "sve2"], "processors": 2, "implementer": "0x41",
                                   "variant": "0x0", "part": "0xd4f", "revision": "1"}


def test_missing_file_gives_nothing(tmp_path):
    assert cli.cpuinfo(str(tmp_path / "none")) == {}


def test_cgroup_limits(tmp_path):
    (tmp_path / "cgroup").write_text("0::/system.slice/job.scope\n")
    d = tmp_path / "fs" / "system.slice" / "job.scope"
    d.mkdir(parents=True)
    (d / "cpu.max").write_text("800000 100000\n")
    (d / "memory.max").write_text("17179869184\n")
    assert cli.cgroup_limits(str(tmp_path / "cgroup"), str(tmp_path / "fs")) == \
        {"cpu.max": "800000 100000", "memory.max": "17179869184"}
    (tmp_path / "v1").write_text("12:memory:/job\n")
    assert cli.cgroup_limits(str(tmp_path / "v1"), str(tmp_path / "fs")) == {}


def test_metric_log_meta_carries_host(tmp_path, monkeypatch):
    wf = tmp_path / "wf.json"
    wf.write_text(json.dumps({"stages": [{"name": "a", "cmd": "true", "needs": [], "timeframe": -1,
                                          "labels": [], "cwd": ".", "resources": {"cpu": 1, "mem": 100}}]}))
    met = tmp_path / "met.log"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "host_info", lambda: {"kernel": "K"})
    cli.main(["-f", str(wf), "-tt", "a", "--metric-logfile", str(met), "--action-logfile", str(tmp_path / "act.log")])
    assert "'host': {'kernel': 'K'}" in met.read_text().splitlines()[0]
