#!/usr/bin/env python3
"""Offline tests: the CCDB prefetch list, the pin per object, the allow-list, workflow entries, local objects,
run rewriting, the request time and the time budget."""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import o2dpg_ccdb_prefetch as pf

ANCHOR = 1700000000000
MC = 1760000000000
NOW = 1770000000000
RUN = 544000


def write_list(objects, version=1, **fields):
  f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
  json.dump(dict({"version": version, "pilot": "test", "objects": objects}, **fields), f)
  f.close()
  return f.name


def plan_for(objects, local=(), remaps=None, anchor=ANCHOR, mc=MC, allowlist=("*",)):
  return pf.make_plan({"objects": objects}, RUN, set(local), remaps or {}, anchor, mc, allowlist, now=NOW)


class TestLoadList(unittest.TestCase):

  def test_valid(self):
    data = pf.load_list(write_list([{"path": "TPC/Calib/VDriftTgl", "pin": "anchor"}]))
    self.assertEqual(data["objects"][0]["path"], "TPC/Calib/VDriftTgl")

  def test_wrong_version(self):
    with self.assertRaisesRegex(ValueError, "version 2"):
      pf.load_list(write_list([], version=2))

  def test_bad_pin(self):
    with self.assertRaisesRegex(ValueError, "pin"):
      pf.load_list(write_list([{"path": "A/B/C", "pin": "latest"}]))

  def test_missing_path(self):
    with self.assertRaisesRegex(ValueError, "no path"):
      pf.load_list(write_list([{"pin": "none"}]))

  def test_not_json(self):
    f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
    f.write("{")
    f.close()
    with self.assertRaisesRegex(ValueError, "cannot read"):
      pf.load_list(f.name)

  def test_example_in_contract_format(self):
    data = pf.load_list(write_list([
      {"path": "TPC/Calib/VDriftTgl", "pin": "anchor", "consumers": ["tpcreco"], "local": False},
      {"path": "EMC/Config/SimParam", "pin": "none", "consumers": ["emcdigi"], "local": False}]))
    self.assertEqual(len(data["objects"]), 2)

  def test_time_and_mc_not_after(self):
    data = pf.load_list(write_list([{"path": "A/B/C", "pin": "none", "time": "now"},
                                    {"path": "D/E/F", "pin": "anchor", "time": RUN}], mc_not_after=MC))
    self.assertEqual(data["mc_not_after"], MC)
    with self.assertRaisesRegex(ValueError, "time"):
      pf.load_list(write_list([{"path": "A/B/C", "pin": "none", "time": "later"}]))
    with self.assertRaisesRegex(ValueError, "mc_not_after"):
      pf.load_list(write_list([], mc_not_after="today"))


class TestAllowList(unittest.TestCase):

  def test_load(self):
    f = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False)
    f.write("# comment\n\nTPC/Calib/TimeGainMC  # reason\n/TPC/Calib/CorrectionMapMC*/\n")
    f.close()
    self.assertEqual(pf.load_allowlist(f.name), ["TPC/Calib/TimeGainMC", "TPC/Calib/CorrectionMapMC*"])

  def test_shipped_list_is_readable(self):
    self.assertIsInstance(pf.load_allowlist(pf.DEFAULT_ALLOWLIST), list)

  def test_allow_listed_keeps_none(self):
    plan = plan_for([{"path": "TPC/Calib/CorrectionMapMCRef", "pin": "none"}], allowlist=["TPC/Calib/CorrectionMapMC*"])
    self.assertEqual((plan[0]["pin"], plan[0]["not_after"]), ("none", MC))

  def test_not_allow_listed_gets_anchor(self):
    plan = plan_for([{"path": "EMC/Config/SimParam", "pin": "none"}], allowlist=["TPC/Calib/TimeGainMC"])
    self.assertEqual((plan[0]["pin"], plan[0]["not_after"]), ("anchor", ANCHOR))
    self.assertIn("allow-list", plan[0]["notes"][0])

  def test_alignment_gets_anchor_with_empty_list(self):
    plan = plan_for([{"path": "ITS/Calib/Align", "pin": "none"}], allowlist=[])
    self.assertEqual(plan[0]["not_after"], ANCHOR)

  def test_no_mc_snapshot_time_gets_anchor(self):
    plan = plan_for([{"path": "TPC/Calib/TimeGainMC", "pin": "none"}], mc=None, allowlist=["TPC/Calib/TimeGainMC"])
    self.assertEqual((plan[0]["pin"], plan[0]["not_after"]), ("anchor", ANCHOR))
    self.assertIn("mc_not_after", plan[0]["notes"][0])

  def test_reco_reader_reported_only_when_allow_listed(self):
    data = {"objects": [{"path": "A/B/C", "pin": "none", "consumers": ["tpcreco", "tpcdigi"]},
                        {"path": "D/E/F", "pin": "none", "consumers": ["tpcdigi"]},
                        {"path": "G/H/I", "pin": "none", "consumers": ["geomprefetch"]},
                        {"path": "J/K/L", "pin": "none", "consumers": ["tpcreco"]},
                        {"path": "M/N/O", "pin": "anchor", "consumers": ["tpcreco"]}]}
    labels = {"tpcreco": ["RECO"], "tpcdigi": ["DIGI"], "geomprefetch": []}
    self.assertEqual(pf.pin_label_conflicts(data, labels, ["A/*", "D/*", "G/*", "M/*"]),
                     [("A/B/C", ["tpcreco"]), ("G/H/I", ["geomprefetch"])])


class TestPin(unittest.TestCase):

  def test_anchor_uses_anchor_pin(self):
    self.assertEqual(pf.not_after_for("anchor", ANCHOR, MC), ANCHOR)

  def test_anchor_without_pin(self):
    self.assertIsNone(pf.not_after_for("anchor", None, MC))
    self.assertIsNone(pf.not_after_for("anchor", pf.NO_PIN, MC))

  def test_none_uses_mc_pin(self):
    self.assertEqual(pf.not_after_for("none", ANCHOR, MC), MC)
    self.assertIsNone(pf.not_after_for("none", ANCHOR, None))

  def test_plan_pins(self):
    plan = plan_for([{"path": "TPC/Calib/VDriftTgl", "pin": "anchor"}, {"path": "EMC/Config/SimParam", "pin": "none"}])
    pins = {e["path"]: e["not_after"] for e in plan}
    self.assertEqual(pins, {"TPC/Calib/VDriftTgl": ANCHOR, "EMC/Config/SimParam": MC})


class TestTime(unittest.TestCase):

  def test_job_now_and_fixed(self):
    plan = plan_for([{"path": "A/B/C", "pin": "anchor"}, {"path": "D/E/F", "pin": "none", "time": "now"},
                     {"path": "G/H/I", "pin": "anchor", "time": RUN}])
    self.assertEqual([e["timestamp"] for e in plan], [None, MC, RUN])

  def test_now_without_mc_snapshot_time(self):
    plan = plan_for([{"path": "D/E/F", "pin": "none", "time": "now"}], mc=None)
    self.assertEqual(plan[0]["timestamp"], NOW)


class TestWorkflowEntries(unittest.TestCase):

  def test_loopers_defaults(self):
    entries, keys = pf.loopers_entries(["", "GenTPCLoopers.colsys=pp"])
    self.assertEqual([e["path"] for e in entries], ["Users/m/mgiacalo/WGAN_ExtGenPair", "Users/m/mgiacalo/WGAN_ExtGenCompton",
                                                   "Users/m/mgiacalo/ClustersTrackRatio"])
    self.assertTrue(all(e["host"] == pf.FIXED_HOST and e["time"] == "now" and e["pin"] == "none" for e in entries))
    self.assertIn("GenTPCLoopers.nclxrate=ccdb://Users/m/mgiacalo/ClustersTrackRatio", keys)

  def test_loopers_user_values(self):
    entries, keys = pf.loopers_entries(["GenTPCLoopers.model_pairs=ccdb://Users/x/Pairs/model.onnx;"
                                        "GenTPCLoopers.nclxrate=alien:///alice/x.root"])
    self.assertEqual([e["path"] for e in entries], ["Users/x/Pairs", "Users/m/mgiacalo/WGAN_ExtGenCompton"])
    self.assertIn("GenTPCLoopers.nclxrate=alien:///alice/x.root", keys)

  def test_loopers_vetoed(self):
    self.assertEqual(pf.loopers_entries(["GenTPCLoopers.loopersVeto=true"]), (None, ""))

  def test_workflow_entries(self):
    paths = {e["path"]: e for e in pf.workflow_entries(RUN, with_tpc=True)}
    self.assertEqual(paths["RCT/Info/RunInformation"]["time"], RUN)
    self.assertEqual(paths["TPC/Config/RunInfoV2"]["pin"], "anchor")
    self.assertNotIn("TPC/Config/RunInfoV2", {e["path"] for e in pf.workflow_entries(RUN, with_tpc=False)})

  def test_workflow_entry_replaces_list_entry(self):
    data = pf.add_workflow_entries({"objects": [{"path": "TPC/Config/RunInfoV2", "pin": "none"},
                                                {"path": "A/B/C", "pin": "anchor"}]},
                                   pf.workflow_entries(RUN, with_tpc=True))
    by = {e["path"]: e for e in pf.make_plan(data, RUN, set(), {}, ANCHOR, MC, [], now=NOW)}
    self.assertEqual(by["TPC/Config/RunInfoV2"]["not_after"], ANCHOR)
    self.assertEqual(by["TPC/Config/RunInfoV2"]["host"], pf.FIXED_HOST)
    self.assertEqual(by["RCT/Info/RunInformation"]["timestamp"], RUN)

  def test_workflow_entries_not_subject_to_allow_list(self):
    entries, _ = pf.loopers_entries([])
    remaps = {e["path"]: "http://other" for e in entries}
    plan = pf.make_plan({"objects": entries}, RUN, set(), remaps, ANCHOR, None, [], now=NOW)
    # as the generator: no pin, the current time, its own host
    self.assertTrue(all(e["pin"] == "none" and e["not_after"] is None and e["timestamp"] == NOW
                        and e["host"] == pf.FIXED_HOST for e in plan))


class TestLocal(unittest.TestCase):

  def test_local_skipped_whatever_the_list_says(self):
    local = pf.workflow_local_paths(with_parallel_world=0, its_ideal=1)
    plan = plan_for([{"path": "GLO/Config/GRPECS", "pin": "anchor", "local": False},
                     {"path": "ITS/Calib/Align", "pin": "none", "local": False},
                     {"path": "TPC/Calib/VDriftTgl", "pin": "anchor", "local": True}], local=local)
    actions = {e["path"]: e["action"] for e in plan}
    self.assertEqual(actions, {"GLO/Config/GRPECS": "skip-local", "ITS/Calib/Align": "skip-local", "TPC/Calib/VDriftTgl": "fetch"})

  def test_local_set_follows_geometry_options(self):
    self.assertIn("ITS/Calib/Align", pf.workflow_local_paths(0, 1))
    self.assertNotIn("ITS/Calib/Align", pf.workflow_local_paths(1, 0))
    self.assertNotIn("ITS/Config/Geometry", pf.workflow_local_paths(1, 0))
    for p in ("GLO/Config/GRPECS", "GLO/Config/GRPMagField", "GLO/Config/GRPLHCIF", "GLO/Calib/MeanVertex",
              "GLO/Config/GeometryAligned", "MFT/Config/Geometry"):
      self.assertIn(p, pf.workflow_local_paths(1, 0))


class TestRunRewrite(unittest.TestCase):

  def test_split_metadata(self):
    self.assertEqual(pf.split_metadata("CTP/Calib/Scalers/runNumber=559348"), ("CTP/Calib/Scalers", {"runNumber": "559348"}))
    self.assertEqual(pf.split_metadata("/TPC/Calib/VDriftTgl/"), ("TPC/Calib/VDriftTgl", {}))

  def test_run_rewritten(self):
    plan = plan_for([{"path": "CTP/Calib/Scalers/runNumber=559348", "pin": "anchor"}])
    self.assertEqual(plan[0]["path"], "CTP/Calib/Scalers")
    self.assertEqual(plan[0]["metadata"], {"runNumber": str(RUN)})
    self.assertIn("559348", plan[0]["notes"][0])

  def test_same_cache_path_merged(self):
    plan = plan_for([{"path": "CTP/Calib/Scalers", "pin": "none", "consumers": ["a"]},
                     {"path": "CTP/Calib/Scalers/runNumber=559348", "pin": "anchor", "consumers": ["b"]}])
    self.assertEqual(len(plan), 1)
    self.assertEqual(plan[0]["metadata"], {"runNumber": str(RUN)})
    self.assertEqual(plan[0]["pin"], "anchor")
    self.assertEqual(plan[0]["consumers"], ["a", "b"])


class TestRemap(unittest.TestCase):

  def test_parse(self):
    r = pf.parse_remappings("https://alice-ccdb.cern.ch/TestReco/=TPC/Calib/TimeGain;file:///tmp/c=ITS/Calib/Align,MFT/Calib/Align")
    self.assertEqual(r, {"TPC/Calib/TimeGain": "https://alice-ccdb.cern.ch/TestReco/",
                         "ITS/Calib/Align": "file:///tmp/c", "MFT/Calib/Align": "file:///tmp/c"})

  def test_bad(self):
    with self.assertRaises(ValueError):
      pf.parse_remappings("alice-ccdb.cern.ch=A/B/C")

  def test_plan_honours_remaps(self):
    remaps = pf.parse_remappings("http://other=TPC/Calib/TimeGain;file:///x=MFT/Calib/Align")
    plan = plan_for([{"path": "TPC/Calib/TimeGain", "pin": "anchor"}, {"path": "MFT/Calib/Align", "pin": "anchor"}], remaps=remaps)
    by = {e["path"]: e for e in plan}
    self.assertEqual(by["TPC/Calib/TimeGain"]["host"], "http://other")
    self.assertEqual(by["MFT/Calib/Align"]["action"], "skip-file-remap")


class TestValidity(unittest.TestCase):

  def test_inside(self):
    self.assertIsNotNone(pf.validity_warning(150, 100, 200))

  def test_outside(self):
    self.assertIsNone(pf.validity_warning(250, 100, 200))
    self.assertIsNone(pf.validity_warning(200, 100, 200))
    self.assertIsNone(pf.validity_warning(None, 100, 200))


class FakeFetcher:
  """Writes a file for paths in 'good', fails 'flaky' paths a given number of times, always fails others."""

  def __init__(self, good=(), flaky=None, headers=None):
    self.good = set(good)
    self.flaky = dict(flaky or {})
    self.headers = headers or {"ETag": '"abc"', "Valid-From": "0", "Valid-Until": "150"}
    self.calls = []

  def fetch(self, host, path, metadata, timestamp, not_after, targetdir):
    self.calls.append((path, not_after, timestamp))
    if path in self.flaky and self.flaky[path] > 0:
      self.flaky[path] -= 1
      return None
    if path in self.good or path in self.flaky:
      os.makedirs(os.path.join(targetdir, path), exist_ok=True)
      with open(os.path.join(targetdir, path, "snapshot.root"), "wb") as f:
        f.write(b"x" * 10)
      return dict(self.headers)
    return None


class FakeClock:
  """Time that only advances when the code sleeps."""

  def __init__(self):
    self.t = 0.

  def sleep(self, s):
    self.t += s

  def __call__(self):
    return self.t


class TestRunPrefetch(unittest.TestCase):

  def setUp(self):
    self.cache = tempfile.mkdtemp()
    self.missing = []
    self.object_missing = pf.object_missing
    pf.object_missing = lambda host, path, md, ts, na, timeout=10: path in self.missing
    self.clock = FakeClock()

  def tearDown(self):
    pf.object_missing = self.object_missing

  def run_plan(self, objects, fetcher, local=(), budget=600):
    plan = plan_for(objects, local=local)
    return pf.run_prefetch(plan, self.cache, "http://ccdb", 100, 200, budget=budget, backoff=1, fetcher=fetcher,
                           sleep=self.clock.sleep, clock=self.clock)

  def test_fetch_and_skip_local(self):
    fetcher = FakeFetcher(good=["A/B/C"])
    results, rc = self.run_plan([{"path": "A/B/C", "pin": "none"}, {"path": "GLO/Config/GRPECS", "pin": "anchor"}],
                                fetcher, local=["GLO/Config/GRPECS"])
    self.assertEqual(rc, 0)
    self.assertEqual([c[0] for c in fetcher.calls], ["A/B/C"])
    self.assertTrue(os.path.isfile(os.path.join(self.cache, "A/B/C/snapshot.root")))
    self.assertFalse(os.path.exists(os.path.join(self.cache, "GLO/Config/GRPECS")))
    self.assertEqual(results[0]["bytes"], 10)
    self.assertIn("warning", results[0])  # validity ends at 150, inside [100, 200]

  def test_retry_then_success(self):
    fetcher = FakeFetcher(flaky={"A/B/C": 2})
    results, rc = self.run_plan([{"path": "A/B/C", "pin": "anchor"}], fetcher)
    self.assertEqual(rc, 0)
    self.assertEqual(len(fetcher.calls), 3)
    self.assertEqual(fetcher.calls[0][1], ANCHOR)

  def test_entry_time_used(self):
    fetcher = FakeFetcher(good=["A/B/C", "D/E/F"])
    results, rc = self.run_plan([{"path": "A/B/C", "pin": "anchor"}, {"path": "D/E/F", "pin": "anchor", "time": RUN}], fetcher)
    self.assertEqual([c[2] for c in fetcher.calls], [100, RUN])
    self.assertNotIn("warning", results[1])  # the validity diagnostic is about the job's time span

  def test_redirect_labelled(self):
    fetcher = FakeFetcher(good=["TPC/Config/RunInfoV2"], headers={"Valid-From": "7", "Valid-Until": "8", "Redirect": "/TPC/Config/FEE/7/x"})
    results, rc = self.run_plan([{"path": "TPC/Config/RunInfoV2", "pin": "anchor"}], fetcher)
    self.assertEqual(results[0]["redirect"], "/TPC/Config/FEE/7/x")

  def test_headers_cached_for_header_reads(self):
    fetcher = FakeFetcher(good=["RCT/Info/RunInformation"], headers={"Valid-From": str(RUN), "Valid-Until": str(RUN + 1), "SOR": "5"})
    data = {"objects": pf.workflow_entries(RUN, with_tpc=False)}
    plan = pf.make_plan(data, RUN, set(), {}, ANCHOR, MC, [], now=NOW)
    pf.run_prefetch(plan, self.cache, "http://ccdb", 100, 200, budget=60, backoff=1, fetcher=fetcher,
                    sleep=self.clock.sleep, clock=self.clock)
    with open(os.path.join(self.cache, "RCT/Info/RunInformation", str(RUN), "header.json")) as f:
      self.assertEqual(json.load(f)["SOR"], "5")

  def test_missing_is_a_warning(self):
    self.missing = ["A/B/C"]
    results, rc = self.run_plan([{"path": "A/B/C", "pin": "none"}], FakeFetcher())
    self.assertEqual(rc, 0)
    self.assertEqual(results[0]["status"], "missing")

  def test_unreachable_stops_within_budget(self):
    fetcher = FakeFetcher(good=["D/E/F"])
    results, rc = self.run_plan([{"path": "A/B/C", "pin": "none"}, {"path": "D/E/F", "pin": "none"}], fetcher, budget=60)
    self.assertEqual(rc, pf.EXIT_FETCH_FAILED)
    self.assertLessEqual(self.clock.t, 60)
    self.assertEqual([r["status"] for r in results], ["failed", "not-attempted"])
    self.assertNotIn("D/E/F", [c[0] for c in fetcher.calls])

  def test_budget_shared_by_all_objects(self):
    # the first object uses most of the budget with retries; the second has what is left
    fetcher = FakeFetcher(flaky={"A/B/C": 3})
    results, rc = self.run_plan([{"path": "A/B/C", "pin": "none"}, {"path": "D/E/F", "pin": "none"}], fetcher, budget=30)
    self.assertEqual([r["status"] for r in results], ["fetched", "failed"])
    self.assertLessEqual(self.clock.t, 30)

  def test_existing_cache_file_replaced(self):
    os.makedirs(os.path.join(self.cache, "A/B/C"))
    with open(os.path.join(self.cache, "A/B/C/snapshot.root"), "wb") as f:
      f.write(b"old")
    self.run_plan([{"path": "A/B/C", "pin": "none"}], FakeFetcher(good=["A/B/C"]))
    self.assertEqual(os.path.getsize(os.path.join(self.cache, "A/B/C/snapshot.root")), 10)


if __name__ == "__main__":
  unittest.main()
