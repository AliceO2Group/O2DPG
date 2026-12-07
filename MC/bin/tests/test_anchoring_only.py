#!/usr/bin/env python3
"""Offline test: --anchoring-only writes what the anchoring determined and exits before the workflow step."""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

os.environ.setdefault("O2DPG_ROOT", os.path.dirname(os.path.dirname(os.path.dirname(HERE))))

# The CCDB reads are replaced below, so stand-ins for ROOT and pandas suffice where they are missing.
for name in ("ROOT", "pandas"):
    try:
        __import__(name)
    except ImportError:
        stub = types.ModuleType(name)
        stub.o2 = stub.TFile = stub.TString = stub.TBufferJSON = stub.TClass = stub.std = None
        sys.modules[name] = stub

try:
    import o2dpg_sim_workflow_anchored as anchored
except ImportError:                                    # pragma: no cover
    anchored = None

RUN = 571238
SOR = 1755000000000
EOR = SOR + 3600 * 1000
FIRST_ORBIT = 1000000
ORBITS_PER_TF = 32
DETECTORS = "ITS,TPC,TRD,TOF,HMP,MCH,FT0,FV0,FDD,CTP"


class FakeLHCIF:
    """GRPLHCIF of a p-p run at 13.6 TeV with 2340 colliding bunches."""
    getSqrtS = lambda self: 13600.0
    getBeamEnergyPerNucleonInGeV = lambda self, direction: 6800.0
    getAtomicNumberB1 = lambda self: 1
    getAtomicNumberB2 = lambda self: 1
    getBunchFilling = lambda self: types.SimpleNamespace(getNBunches=lambda: 2340)


@unittest.skipIf(anchored is None, "o2dpg_sim_workflow_anchored not importable")
class TestAnchoringOnly(unittest.TestCase):

    def run_main(self, *extra):
        """main() with every CCDB read replaced by fixtures; returns its exit value, the file and the workflow calls."""
        raw = lambda ts: 0.0 if ts > EOR - 60000 else 300000.0 + (ts - SOR) / 1000.
        patches = {
            "CCDBAccessor": lambda url: object(),
            "o2": types.SimpleNamespace(constants=types.SimpleNamespace(lhc=types.SimpleNamespace(
                BeamDirection=types.SimpleNamespace(BeamA=0, BeamC=1)))),
            "retrieve_Aggregated_RunInfos": lambda run: {"SOR": SOR, "EOR": EOR, "FirstOrbit": FIRST_ORBIT,
                                                         "LastOrbit": FIRST_ORBIT + 40000000,
                                                         "OrbitsPerTF": ORBITS_PER_TF, "detList": DETECTORS},
            "retrieve_ITS_RampDuration": lambda reader, ts: 5000,
            "retrieve_CTPScalers": lambda reader, run, timestamp=None: object(),
            "retrieve_GRPLHCIF": lambda reader, ts: FakeLHCIF(),
            "make_CTP_raw_rate_source": lambda run, ts, col: (raw, "T0VTX"),
            "determine_last_collision_time": lambda raw_rate_at, scalers, run_end: EOR - 60000,
            "retrieve_field": lambda reader, ts: {"l3_current_A": 30000.0, "dipole_current_A": 6000.0, "nominal_l3_kG": 5},
        }
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "anchoring.json")
            argv = ["o2dpg_sim_workflow_anchored.py", "--run-number", str(RUN), "-tf", "2", "--anchoring-only", out, *extra,
                    "--", "-gen", "pythia8", "-col", "pp", "-eCM", "13600"]
            with mock.patch.multiple(anchored, **patches), mock.patch.object(sys, "argv", argv), \
                 mock.patch.object(anchored.subprocess, "check_output") as workflow, \
                 mock.patch.dict(os.environ, {"O2DPG_RELEASE": "daily-20261207-0000-1"}):
                os.environ.pop("ALIEN_JDL_WORKFLOWDETECTORS", None)
                rc = anchored.main()
            with open(out) as f:
                return rc, json.load(f), workflow

    def test_writes_the_anchoring_and_exits_before_the_workflow(self):
        rc, doc, workflow = self.run_main()
        self.assertEqual(rc, 0)
        workflow.assert_not_called()
        self.assertEqual(doc["run"], RUN)
        self.assertEqual((doc["sor"], doc["eor"], doc["collisions_end"]), (SOR, EOR, EOR - 60000))
        self.assertEqual(doc["collision_system"], "pp")
        self.assertEqual(doc["eCM"], 13600.0)
        self.assertEqual(doc["detectors"], DETECTORS.split(","))
        self.assertEqual((doc["orbits_per_tf"], doc["first_orbit"], doc["colliding_bunches"]), (ORBITS_PER_TF, FIRST_ORBIT, 2340))
        self.assertGreater(doc["effective_sor"], SOR)
        self.assertEqual(doc["field"]["nominal_l3_kG"], 5)
        self.assertEqual(doc["o2dpg_version"], "daily-20261207-0000-1")
        self.assertEqual(doc["ctp_source"], "T0VTX")

    def test_ten_rates_evenly_over_the_run_by_default(self):
        _, doc, _ = self.run_main()
        rates = doc["interaction_rate"]
        self.assertEqual(len(rates), 10)
        times = [r["timestamp"] for r in rates]
        self.assertEqual(times, sorted(times))
        self.assertTrue(doc["effective_sor"] < times[0] and times[-1] < doc["collisions_end"])
        for r in rates:
            self.assertGreater(r["raw_hz"], 0)
            self.assertGreater(r["rate_hz"], r["raw_hz"])  # the pile-up and efficiency correction

    def test_rates_at_given_timestamps(self):
        _, doc, _ = self.run_main("--rate-at", f"{SOR + 600000},{EOR - 1000}")
        rates = doc["interaction_rate"]
        self.assertEqual([r["timestamp"] for r in rates], [SOR + 600000, EOR - 1000])
        # no collisions at the end of the run: the raw rate is 0 and there is no corrected rate
        self.assertEqual((rates[1]["raw_hz"], rates[1]["rate_hz"]), (0.0, None))

    def test_default_rate_times(self):
        self.assertEqual(anchored.default_rate_times(0, 1000, 4), [125, 375, 625, 875])


if __name__ == "__main__":
    unittest.main()
