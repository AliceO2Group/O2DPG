#!/usr/bin/env python3

import sys
import time
import argparse
from os import environ, makedirs
from os.path import join, expanduser, exists, dirname
from os.path import split as ossplit
from copy import deepcopy
import array as arr
import os
import requests
import re
import json
import math
import pandas as pd
import subprocess
import shlex

# hack to find the script for meta upload
o2dpg_root = os.environ.get("O2DPG_ROOT")
if o2dpg_root is None:
  raise EnvironmentError("O2DPG_ROOT is not set in the environment.")
mc_prodinfo_path = os.path.abspath(os.path.join(o2dpg_root, "MC", "prodinfo"))
sys.path.append(mc_prodinfo_path)
from mcprodinfo_ccdb_upload import MCProdInfo, publish_MCProdInfo, production_output_dir, publishing_disabled
import dataclasses

# Creates a time anchored MC workflow; positioned within a given run-number (as function of production size etc)

# Example:
#  ${O2DPG_ROOT}/MC/bin/o2dpg_sim_workflow_anchored.py -tf 500 --split-id ${s} --cycle ${cycle} --prod-split 100 --run-number 505600         \
#                                                       -- -gen pythia8 -eCM 900 -col pp -gen pythia8 -proc inel                             \
#                                                           -ns 22 -e TGeant4                                                                \
#                                                           -j 8 -interactionRate 2000                                                       \
#                                                           -field +2                                                                        \
#                                                           -confKey "Diamond.width[2]=6"
# (the first set of arguments is used to determine anchoring point; the second set of arguments are passed forward to workflow creation)


# this is PyROOT; enables reading ROOT C++ objects
from ROOT import o2, TFile, TString, TBufferJSON, TClass, std

# some global constants
# this should be taken from the C++ code (via PyROOT and library access to these constants)
LHCMaxBunches = 3564;                           # max N bunches
LHCRFFreq = 400.789e6;                          # LHC RF frequency in Hz
LHCBunchSpacingNS = 10 * 1.e9 / LHCRFFreq;      # bunch spacing in ns (10 RFbuckets)
LHCOrbitNS = LHCMaxBunches * LHCBunchSpacingNS; # orbit duration in ns
LHCOrbitMUS = LHCOrbitNS * 1e-3;                # orbit duration in \mus
LHCBunchSpacingMUS = LHCBunchSpacingNS * 1e-3   # bunch spacing in mus

# these need to go into a module / support layer
class CCDBAccessor:
    def __init__(self, url):
        # This is used for some special operations
        self.api = o2.ccdb.CcdbApi()
        self.api.init(url)

        # this is used for the actual fetching for now
        o2.ccdb.BasicCCDBManager.instance().setURL(url)
        # we allow nullptr responsens and will treat it ourselves
        o2.ccdb.BasicCCDBManager.instance().setFatalWhenNull(False)

    def fetch(self, path, obj_type, timestamp=None, meta_info=None):
        """
        TODO We could use CcdbApi::snapshot at some point, needs revision
        """

        if not timestamp:
            timestamp = o2.ccdb.BasicCCDBManager.instance().getTimestamp()
        else:
            o2.ccdb.BasicCCDBManager.instance().setTimestamp(timestamp)

        if not meta_info:
            obj = o2.ccdb.BasicCCDBManager.instance().get[obj_type](path)
        else:
            obj = o2.ccdb.BasicCCDBManager.instance().get[obj_type](path, meta_info)

        return timestamp, obj

    def get_run_duration(self, run_number):
       return o2.ccdb.BasicCCDBManager.instance().getRunDuration(run_number)

    def fetch_header(self, path, timestamp=None):
        meta_info = std.map["std::string", "std::string"]()
        if timestamp is None:
            timestamp = -1
        header = self.api.retrieveHeaders(path, meta_info, timestamp)
        return header


def retrieve_CCDBObject_asJSON(ccdbreader, path, timestamp, objtype_external = None):
    """
    Retrieves a CCDB object as a JSON/dictionary.
    No need to know the type of the object a-priori.
    """
    header = ccdbreader.fetch_header(path, timestamp)
    if not header:
       print(f"WARNING: Could not get header for path ${path} and timestamp {timestamp}")
       return None
    objtype=header["ObjectType"]
    if objtype == None:
       objtype = objtype_external
    if objtype == None:
       return None

    ts, obj = ccdbreader.fetch(path, objtype, timestamp)
    # convert object to json
    jsonTString = TBufferJSON.ConvertToJSON(obj, TClass.GetClass(objtype))
    return json.loads(jsonTString.Data())


def retrieve_Aggregated_RunInfos(run_number):
    """
    Retrieves start of run (sor), end of run (eor) and other global parameters by using the
    AggregatedRunInfo object in O2 which takes care of building the information consistently.
    This is the prefered way over older function "retrieve_params_fromGRPECS_and_OrbitReset".
    """

    runInfo = o2.parameters.AggregatedRunInfo.buildAggregatedRunInfo(o2.ccdb.BasicCCDBManager.instance(), run_number)
    detList = o2.detectors.DetID.getNames(runInfo.grpECS.getDetsReadOut())
    assert (run_number == runInfo.runNumber)
    assert (run_number == runInfo.grpECS.getRun())

    print (f"Detector list from RunInfo/GRPECS is {detList}")
    # potential overwrite in detector list if special env variable ALIEN_JDL_WORKFLOWDETECTORS is set
    detlist_overwrite = os.getenv("ALIEN_JDL_WORKFLOWDETECTORS")
    if detlist_overwrite:
       detList = detlist_overwrite
       print (f"Detector list is overwritten to {detList} via JDL")

    return {"SOR" : runInfo.sor,
            "EOR" : runInfo.eor,
            "FirstOrbit" : runInfo.orbitSOR,
            "LastOrbit" : runInfo.orbitEOR,
            "OrbitsPerTF" : int(runInfo.orbitsPerTF),
            "detList" : detList}


def parse_orbits_per_tf(orbitsPerTF, intRate):
    """
    Function to determine the number of orbits per TF to be used as
    a function of interaction rate.
    """
    if intRate == None or intRate < 0:
       return -1

    # Check if the argument is a single integer, in which case we just use it
    if orbitsPerTF.isdigit():
        return int(orbitsPerTF)

    # Otherwise we assume that the argument is a string of the form
    # a1:b1:o1,a2:b2:o2,...
    # where we apply orbit o2 if the intRate falls between a2 <= intRate < b2.
    ranges = orbitsPerTF.split(',')
    for entry in ranges:
        try:
            a, b, x = map(int, entry.split(':'))
            if a <= intRate < b:
                return x
        except ValueError:
            raise ValueError(f"Invalid format in entry: {entry}")

    # if we didn't find a valid range we return -1 which means
    # that the orbit number will be determined from GRPECS
    return -1


def retrieve_params_fromGRPECS_and_OrbitReset(ccdbreader, run_number, run_start, run_end):
    """
    Retrieves start of run (sor), end of run (eor) and other global parameters from the GRPECS object,
    given a run number. We first need to find the right object
    ... but this is possible with a browsing request and meta_data filtering.
    Optionally, we can pass an existing result from RCT/Info/RunInformation to check for consistency.
    In this case and when information is inconsistent we will take time from RCT and issue a warning message.

    NOTE: This function is deprecated; It should no longer be used and might be removed soon.
    """

    # make a simple HTTP request on the "browsing" endpoint
    url="http://alice-ccdb.cern.ch/browse/GLO/Config/GRPECS/runNumber="+str(run_number)
    ansobject=requests.get(url)
    tokens=ansobject.text.split("\n")

    # look for the FIRST ID and validity token
    ID=None
    VALIDITY=None
    for t in tokens:
      if t.count("ID:") > 0:
        ID=t.split(":")[1]
      if t.count("Validity:") > 0:
        VALIDITY=t.split(":")[1]
      if ID!=None and VALIDITY!=None:
        break

    assert(ID != None)
    assert(VALIDITY != None)

    match_object=re.match("\s*([0-9]*)\s*-\s*([0-9]*)\s*.*", VALIDITY)
    SOV = -1  # start of object validity (not necessarily the same as actual run-start)
    if match_object != None:
      SOV=match_object[1]

    # we make a suitable request (at the start time) --> this gives the actual
    # object, with which we can query the end time as well
    grp=retrieve_CCDBObject_asJSON(ccdbreader, "/GLO/Config/GRPECS" + "/runNumber=" + str(run_number) + "/", int(SOV))

    # check that this object is really the one we wanted based on run-number
    assert(int(grp["mRun"]) == int(run_number))

    # fetch orbit reset to calculate orbitFirst
    _, oreset = ccdbreader.fetch("CTP/Calib/OrbitReset", "vector<Long64_t>", timestamp = run_start)
    print ("All orbit resets")
    for i in range(len(oreset)):
        print (" oreset " + str(i) + " " + str(oreset[i]))

    print ("OrbitReset:", int(oreset[0]))
    orbitFirst = int((1000*run_start - oreset[0])//LHCOrbitMUS)  # calc done in microseconds
    orbitLast = int((1000*run_end - oreset[0])//LHCOrbitMUS)
    print ("OrbitFirst", orbitFirst) # first orbit of this run
    print ("LastOrbit of run", orbitLast)

    # Now fetch the detector list
    print ("DetsReadout-Mask: ", grp["mDetsReadout"]['v'])
    detList = o2.detectors.DetID.getNames(grp["mDetsReadout"]['v'])
    print ("Detector list is ", detList)

    # potential reduction in detector list if special env variable ALIEN_JDL_WORKFLOWDETECTORS is set
    detlist_overwrite = os.getenv("ALIEN_JDL_WORKFLOWDETECTORS")
    if detlist_overwrite:
       detList = detlist_overwrite
       print ("Detector list is overwritten to ", detList)

    # orbitReset.get(run_number)
    return {"FirstOrbit" : orbitFirst, "LastOrbit" : orbitLast, "OrbitsPerTF" : int(grp["mNHBFPerTF"]), "detList" : detList}

def retrieve_GRP(ccdbreader, timestamp):
    """
    retrieves the GRP for a given time stamp
    """
    grp_path = "GLO/GRP/GRP"
    header = ccdbreader.fetch_header(grp_path, timestamp)
    if not header:
       print(f"WARNING: Could not download GRP object for timestamp {timestamp}")
       return None
    ts, grp = ccdbreader.fetch(grp_path, "o2::parameters::GRPObject", timestamp = timestamp)
    return grp

def retrieve_GRPLHCIF(ccdbreader, timestamp):
    """
    retrieves the GRPLHCIF object for a given time stamp
    """
    _, grplhcif = ccdbreader.fetch("GLO/Config/GRPLHCIF", "o2::parameters::GRPLHCIFData", timestamp = timestamp)
    return grplhcif

def retrieve_CTPScalers(ccdbreader, run_number, timestamp=None):
    """
    retrieves the CTP scalers object for a given timestamp and run_number
    and calculates the interation rate to be applied in Monte Carlo digitizers
    """
    path = "CTP/Calib/Scalers/runNumber=" + str(run_number)
    _, ctpscaler = ccdbreader.fetch(path, "o2::ctp::CTPRunScalers", timestamp = timestamp)
    if ctpscaler is not None:
      ctpscaler.convertRawToO2()
      return ctpscaler
    return None

def make_CTP_raw_rate_source(run_number, timestamp, ColSystem):
    """
    A function giving the raw CTP counting rate in Hz at a timestamp in milliseconds, and the name
    of the source it reads.

    Which class to count, at which scaler index and with which scaler type, and how that changed
    over the years, is CTP's business: o2::ctp::CTPRateFetcher knows it, a fixed scaler index does
    not. Only the raw rate is taken from it; the pile-up correction is done below.
    """
    ccdb = o2.ccdb.BasicCCDBManager.instance()
    fetcher = o2.ctp.CTPRateFetcher()
    fetcher.setupRun(run_number, ccdb, int(timestamp), True)
    # "ZNC" without "hadronic" so that the fetcher does not apply the factor 28 itself
    source = "ZNC" if ColSystem == "PbPb" else "T0VTX"

    def raw_rate_at(timestamp_ms):
        return fetcher.fetchNoPuCorr(ccdb, int(timestamp_ms), run_number, source)

    return raw_rate_at, source

def determine_last_collision_time(raw_rate_at, ctpscaler, run_end):
    """
    The end of the run as far as collisions are concerned, in milliseconds.

    Data taking goes on after the collisions stop and the time frames written in between hold
    nothing to simulate: in run 571043 the CTP counts zero over the last 256 s. The run record only
    knows the end of data taking, so ask the scalers. Mirrors the ITS ramp-up adjustment of the
    start of the run.
    """
    times = [float(r.epochTime) for r in ctpscaler.getScalerRecordO2()]
    for i in range(len(times) - 1, 0, -1):
        # interval i spans records i-1 and i; ask in the middle so that getRateGivenT brackets it
        if raw_rate_at(1000. * 0.5 * (times[i - 1] + times[i])) > 0:
            if i == len(times) - 1:
                return run_end
            # counting stopped inside interval i, so the last moment we know of is where it began
            return min(int(1000. * times[i - 1]), run_end)
    return run_end

def retrieve_ITS_RampDuration(ccdbreader, timestamp):
    """
    Retrieves the ITS ramp-up duration for a given timestamp and
    returns it in milliseconds.
    ITS does not deliver digits during a certain ramp-up period so
    the start of run is adjusted accordingly using this value.
    """
    _, ramp_duration = ccdbreader.fetch("ITS/Calib/RampDuration", "vector<float>", timestamp=timestamp)
    if ramp_duration and len(ramp_duration) > 0:
        # The vector contains the duration in seconds, convert to milliseconds
        duration_ms = int(ramp_duration[0] * 1000)
        return duration_ms
    print("WARNING: ITS ramp duration vector is empty, using 0")
    return 0

def milliseconds_to_orbits(milliseconds):
    """
    Number of complete LHC orbits contained in a time span given in milliseconds.
    Rounded up, so that a span used to skip something is never cut short.
    """
    return int(math.ceil(1000. * milliseconds / LHCOrbitMUS))

def shift_anchor_past_ITS_rampup(run_start, first_orbit, orbitsPerTF, ITS_rampup):
    """
    Moves the anchoring point past the ITS ramp-up period, in both of its
    coordinates, and returns the pair (start of run in ms, first orbit).
    The two have to move together: the timeframes a job simulates are placed by
    orbit (first orbit plus the production offset), so shifting only the
    timestamp leaves a job at production offset 0 inside the ramp, where the ITS
    time-dead map masks every chip.
    """
    # round the ramp-up up to whole milliseconds, then to a whole number of timeframes;
    # the truncated millisecond shift then still ends after the ramp and before the orbit
    rampupOrbits = -(-milliseconds_to_orbits(math.ceil(ITS_rampup)) // orbitsPerTF) * orbitsPerTF
    return run_start + int(rampupOrbits * LHCOrbitMUS / 1000.), first_orbit + rampupOrbits

def anchor_origin(run_start, first_orbit, orbitsPerTF, ITS_rampup, explicit_timeframe):
    """
    Returns the (start of run in ms, first orbit) from which timeframes are counted.
    An explicit timeframe ID (MC-DATA embedding) names a timeframe of the data, counted
    from the run's first orbit, so it is not moved past the ITS ramp-up.
    """
    if explicit_timeframe:
        return run_start, first_orbit
    return shift_anchor_past_ITS_rampup(run_start, first_orbit, orbitsPerTF, ITS_rampup)

def retrieve_MinBias_CTPScaler_Rate(raw_rate_at, finaltime, trig_eff_arg, NBunches, ColSystem, eCM, run_number = -1):
    """
    Turns the raw CTP counting rate at finaltime (in milliseconds) into the interaction rate for
    the digitizers. Uses trig_eff_arg when positive, otherwise the efficiency of the collision
    system.

    Returns (interaction rate, raw rate). No collisions at that timestamp gives (None, 0.0) so the
    caller can drop it; anything else unusable gives (None, None), which leaves the externally
    given -interactionRate in place.
    """
    # Fraction of inelastic collisions firing the class counted below: FT0 vertex for pp and the
    # light systems, ZDC for PbPb, where the ratio is above one because the ZDC also sees
    # electromagnetic dissociation.
    trigger_effs = {
        "pp": {
            "1000": 0.68,
            "6000": 0.737,
            "default": 0.759
        },
        "pO": {
            "default": 0.8222
        },
        "Op": {
            "default": 0.8222
        },
        "OO": {
            "default": 0.8677
        },
        "NeNe": {
            "default": 0.9147
        },
        "PbPb": {
            "default": 28.0  # this is ZDC
        }
    }

    # determine first of all the trigger efficiency
    effTrigger = trig_eff_arg
    if effTrigger < 0:
      # Check if ColSystem is defined in trigger_effs
      if ColSystem in trigger_effs:
        if ColSystem == "pp":
          if eCM < 1000:
            effTrigger = trigger_effs["pp"]["1000"]
          elif eCM < 6000:
            effTrigger = trigger_effs["pp"]["6000"]
          else:
            effTrigger = trigger_effs["pp"]["default"]
        else:
          effTrigger = trigger_effs[ColSystem]["default"]
      else:
        effTrigger = 0.759  # The simulation will fail later if the collision system is not defined

    raw_rate = raw_rate_at(finaltime)
    print(f"CTP raw rate at timestamp {finaltime} is {raw_rate} Hz")

    if raw_rate == 0:
      print(f"[WARNING]: The CTP counted no collisions in run {run_number} at timestamp "
            f"{finaltime}; there is nothing to simulate at this moment")
      return None, 0.0

    if not raw_rate > 0:
      print(f"[ERROR]: Could not determine interaction rate for run {run_number} at timestamp "
            f"{finaltime} (raw rate {raw_rate}); Some (external) default used")
      return None, None

    # calculate true rate (input from Chiara Zampolli) using number of bunches
    coll_bunches = NBunches
    if coll_bunches <= 0:
      print(f"[ERROR]: Number of colliding bunches is {coll_bunches} for run {run_number}; "
            f"cannot determine interaction rate; Some (external) default used")
      return None, None

    # invert the Poisson zero-probability to get the mean number of triggering interactions per
    # colliding crossing, then divide by the efficiency to get all of them
    trigger_prob_per_bc = raw_rate / 11245 / coll_bunches
    if trigger_prob_per_bc >= 1.:
      print(f"[ERROR]: Raw scaler rate {raw_rate} Hz is not below the {coll_bunches} * 11245 Hz of "
            f"colliding bunch crossings of run {run_number}; cannot determine interaction rate; "
            f"Some (external) default used")
      return None, None

    mu = - math.log(1. - trigger_prob_per_bc) / effTrigger
    finalRate = coll_bunches * mu * 11245
    return finalRate, raw_rate

def retrieve_field(ccdbreader, timestamp):
    """
    The L3 and dipole currents (A) and the nominal L3 field (kG) at a timestamp, or None.
    """
    _, field = ccdbreader.fetch("GLO/Config/GRPMagField", "o2::parameters::GRPMagField", timestamp = timestamp)
    if field is None:
       return None
    return {"l3_current_A": float(field.getL3Current()), "dipole_current_A": float(field.getDipoleCurrent()),
            "nominal_l3_kG": int(field.getNominalL3Field())}

def default_rate_times(start, end, n = 10):
    """
    n timestamps (ms) evenly over [start, end]: the middle of each of n equal intervals.
    """
    return [int(start + (i + 0.5) * (end - start) / n) for i in range(n)]

def rate_series(timestamps, rate_at):
    """
    The interaction rate at each timestamp (ms): raw CTP rate and the corrected rate.
    rate_at(ts) returns (corrected, raw) as retrieve_MinBias_CTPScaler_Rate does.
    """
    out = []
    for ts in timestamps:
       rate, raw = rate_at(ts)
       out.append({"timestamp": int(ts), "raw_hz": raw, "rate_hz": rate})
    return out

def anchoring_record(run_number, run_start, run_end, effective_run_start, collisions_end, GLOparams,
                     effective_first_orbit, col_system, eCM, e1, e2, n_bunches, field, rates):
    """
    What the anchoring of a run determined, as written by --anchoring-only.
    """
    detectors = str(GLOparams["detList"])
    return {"version": 1,
            "run": run_number,
            "sor": int(run_start), "eor": int(run_end),
            "effective_sor": int(effective_run_start), "collisions_end": int(collisions_end),
            "collision_system": col_system, "eCM": eCM, "e1": e1, "e2": e2,
            "detectors": [d for d in re.split(r"[,\s]+", detectors) if d],
            "detectors_overwritten": bool(os.getenv("ALIEN_JDL_WORKFLOWDETECTORS")),
            "orbits_per_tf": int(GLOparams["OrbitsPerTF"]),
            "first_orbit": int(GLOparams["FirstOrbit"]), "last_orbit": int(GLOparams["LastOrbit"]),
            "effective_first_orbit": int(effective_first_orbit),
            "colliding_bunches": int(n_bunches),
            "field": field,
            "interaction_rate": rates,
            "o2dpg_version": os.getenv("O2DPG_RELEASE") or os.getenv("O2DPG_VERSION"),
            "o2dpg_root": os.getenv("O2DPG_ROOT")}

def determine_timestamp(sor, eor, splitinfo, cycle, ntf, HBF_per_timeframe = 256):
    """
    Determines the timestamp and production offset variable based
    on the global properties of the production (MC split, etc) and the properties
    of the run. ntf is the number of timeframes per MC job
    Args:
        sor: int
            start-of-run in milliseconds since epoch
        eor: int
            end-of-run in milliseconds since epoch
        splitinfo: tuple (int, int)
            splitinfo[0]: split ID of this job
            splitinfo[1]: total number of jobs to split into
        cycle: int
            cycle of this productions. Typically a run is not entirely filled by and anchored simulation
            but only a proportion of events is simulated.
            With increasing number of cycles, the data run is covered more and more.
        ntf: int
            number of timeframes
        HBF_per_timeframe: int
            number of orbits per timeframe
    Returns:
        int: timestamp in milliseconds
        int: production offset aka "which timeslot in this production to simulate"
    """
    totaljobs = splitinfo[1]
    thisjobID = splitinfo[0]
    # length of this run in micro seconds, since we use the orbit duration in micro seconds
    time_length_inmus = 1000 * (eor - sor)

    # figure out how many timeframes fit into this run range
    # take the number of orbits per timeframe and multiply by orbit duration to calculate how many timeframes fit into this run
    ntimeframes = time_length_inmus / (HBF_per_timeframe * LHCOrbitMUS)
    # also calculate how many orbits fit into the run range
    print (f"This run has space for {ntimeframes} timeframes")

    # figure out how many timeframes can maximally be covered by one job
    maxtimeframesperjob = ntimeframes / totaljobs
    print (f"Each job can do {maxtimeframesperjob} maximally at a prod split of {totaljobs}")
    print (f"With each job doing {ntf} timeframes, this corresponds to a filling rate of {ntf / maxtimeframesperjob}")
    # filling rate should be smaller than 100%
    assert(ntf <= maxtimeframesperjob)

    # each cycle populates more and more run range. The maximum number of cycles to populate the run fully is:
    maxcycles = maxtimeframesperjob / ntf
    print (f"We can do this amount of cycle iterations to achieve 100%: {maxcycles}")

    # overall, we have maxcycles * totaljobs slots to fill the run range with ntf timeframes per slot
    # figure out in which slot to simulate
    production_offset = int(thisjobID * maxcycles) + cycle
    # add the time difference of this slot to start-of-run to get the final timestamp
    timestamp_of_production = sor + production_offset * ntf * HBF_per_timeframe * LHCOrbitMUS / 1000
    # this is a closure test. If we had perfect floating point precision everywhere, it wouldn't fail.
    # But since we don't have that and there are some int casts as well, better check again.
    assert (timestamp_of_production >= sor)
    assert (timestamp_of_production <= eor)
    return int(timestamp_of_production), production_offset

def determine_timestamp_from_timeframeID(sor, eor, timeframeID, HBF_per_timeframe = 256):
    """
    Determines the timestamp based on the given timeframeID within a run
    Args:
        sor: int
            start-of-run in milliseconds since epoch
        eor: int
            end-of-run in milliseconds since epoch
        timeframeID: int
            timeframe id
        HBF_per_timeframe: int
            number of orbits per timeframe
    Returns:
        int: timestamp in milliseconds
    """
    # length of this run in micro seconds, since we use the orbit duration in micro seconds

    timestamp_of_production = sor + timeframeID * HBF_per_timeframe * LHCOrbitMUS / 1000
    # this is a closure test. If we had perfect floating point precision everywhere, it wouldn't fail.
    # But since we don't have that and there are some int casts as well, better check again.
    assert (timestamp_of_production >= sor)
    # no upper bound: a timeframe taken from data may start after the end of run recorded in CCDB
    return int(timestamp_of_production)

def conditions_timestamp(timestamp, eor):
    """
    The timestamp for condition lookups of a timeframe taken from data. A timeframe starting after
    the recorded end of run keeps its position in the run, but its conditions are read just before
    the end of run, where the run's objects are still valid.
    """
    return min(timestamp, eor - 1)

def rate_lookup_time(timestamp, run_start, collisions_end, explicit_timeframe):
    """
    The time at which to read the CTP interaction rate. For a timeframe taken from data, which
    may lie past the last CTP scaler record, this is clamped to just before the collisions end.
    """
    if explicit_timeframe:
        return max(run_start, min(timestamp, collisions_end - 1000))
    return timestamp

def exclude_timestamp(ts, orbit, run, filename, global_run_params):
    """
    Checks if timestamp ts (or orbit) falls within a bad data period.
    Returns true if this timestamp should be excluded; false otherwise
    
    ts is supposed to be in milliseconds
    orbit is some orbit after the orbitreset of the run
    """
    if len(filename) == 0:
       return False

    if not os.path.isfile(filename):
       return False

    def parse_file(filename):
      parsed_data = []
      with open(filename, 'r') as file:
        for line in file:
            # Split the line into exactly 4 parts (first three numbers + comment)
            columns = re.split(r'[,\s;\t]+', line.strip(), maxsplit=3)

            if len(columns) < 3:
                continue  # Skip lines with insufficient columns

            try:
                # Extract the first three columns as numbers
                num1, num2, num3 = map(int, columns[:3])  # Assuming integers in the data
                comment = columns[3] if len(columns) > 3 else ""
                parsed_data.append({"Run" : num1, "From" : num2, "To" : num3, "Message" : comment})
            except ValueError:
                continue  # Skip lines where first three columns are not numeric
      return parsed_data

    data = parse_file(filename)
    # print (data)
    df = pd.DataFrame(data) # convert to data frame for easy handling

    # extract data for this run number
    filtered = df[df['Run'] == run]

    # now extract from and to lists
    exclude_list =  list(zip(filtered["From"].to_list() , filtered["To"].to_list()))

    print("Exclusion list has " + str(len(exclude_list)) + " entries")
    if len(exclude_list) == 0:
       return False

    timeframelength_intime = global_run_params["EOR"] - global_run_params["SOR"]
    timeframelength_inorbits = global_run_params["LastOrbit"] - global_run_params["FirstOrbit"]
    total_excluded_fraction = 0
    excluded = False
    for exclusion_entry in exclude_list:
       #
       data_is_in_orbits = exclusion_entry[0] < 1514761200000
       print ("Checking data", exclusion_entry)
       if data_is_in_orbits:
          total_excluded_fraction = total_excluded_fraction + (exclusion_entry[1] - exclusion_entry[0]) / (1.*timeframelength_inorbits)
          if exclusion_entry[0] <= orbit and orbit <= exclusion_entry[1]:
            print ("Excluding orbit ", str(orbit))
            excluded = True
       else:
          total_excluded_fraction = total_excluded_fraction + (exclusion_entry[1] - exclusion_entry[0]) / (1.*timeframelength_intime)
          if exclusion_entry[0] <= ts and ts <= exclusion_entry[1]:
            print ("Excluding timestamp ", str(ts))
            excluded = True

    print(f"This run as globally {total_excluded_fraction} of it's data marked to be exluded")
    return excluded



def main():
    parser = argparse.ArgumentParser(description='Creates an O2DPG simulation workflow, anchored to a given LHC run. The workflows are time anchored at regular positions within a run as a function of production size, split-id and cycle.')

    parser.add_argument("--run-number", type=int, help="Run number to anchor to", required=True)
    parser.add_argument("--ccdb-url", dest="ccdb_url", help="CCDB access RUL", default="http://alice-ccdb.cern.ch")
    parser.add_argument("--prod-split", type=int, help="The number of MC jobs that sample from the given time range",default=1)
    parser.add_argument("--cycle", type=int, help="MC cycle. Determines the sampling offset", default=0)
    parser.add_argument("--split-id", type=int, help="The split id of this job within the whole production --prod-split)", default=0)
    parser.add_argument("-tf", type=int, help="number of timeframes per job", default=1)
    parser.add_argument("--ccdb-IRate", type=bool, help="whether to try fetching IRate from CCDB/CTP", default=True)
    parser.add_argument("--trig-eff", type=float, dest="trig_eff", help="Trigger eff needed for IR (default is automatic mode)", default=-1.0)
    parser.add_argument("--run-time-span-file", type=str, dest="run_span_file", help="Run-time-span-file for exclusions of timestamps (bad data periods etc.)", default="")
    parser.add_argument("--invert-irframe-selection", action='store_true', help="Inverts the logic of --run-time-span-file")
    parser.add_argument("--orbitsPerTF", type=str, help="Force a certain orbits-per-timeframe number; Automatically taken from CCDB if not given.", default="")
    parser.add_argument('--publish-mcprodinfo', action='store_true', default=False, help="Publish MCProdInfo metadata to CCDB")
    parser.add_argument('--timeframeID', type=int, help="If given, anchor to this specific timeframe id within a run. Takes precendence over determination based on (split-id, prod-split, cycle)", default=-1)
    parser.add_argument('--anchoring-only', dest="anchoring_only", type=str, default="", metavar="FILE",
                        help="Write what the anchoring determined for the run to this JSON file and exit before making the workflow")
    parser.add_argument('--rate-at', dest="rate_at", type=str, default="",
                        help="With --anchoring-only: comma-separated timestamps (ms) at which to give the interaction rate; default 10 points evenly over the run")
    parser.add_argument('forward', nargs=argparse.REMAINDER) # forward args passed to actual workflow creation
    args = parser.parse_args()
    print (args)

    # split id should not be larger than production id
    assert(args.split_id <= args.prod_split)

    # make a CCDB accessor object
    ccdbreader = CCDBAccessor(args.ccdb_url)

    # fetch the EOR/SOR/FirstOrbit and other important run parameters
    GLOparams = retrieve_Aggregated_RunInfos(args.run_number)
    run_start = GLOparams["SOR"]
    run_end = GLOparams["EOR"]

    # Adjust the anchoring point using the ITS ramp-up period
    ITS_rampup = retrieve_ITS_RampDuration(ccdbreader, run_start)
    print(f"ITS ramp-up time: {ITS_rampup} ms")
    effective_run_start, effective_first_orbit = anchor_origin(run_start, GLOparams["FirstOrbit"], GLOparams["OrbitsPerTF"], ITS_rampup, args.timeframeID != -1)
    mid_run_timestamp = (effective_run_start + run_end) // 2

    # --------
    # fetch other important global properties needed further below
    # --------
    ctp_scalers = retrieve_CTPScalers(ccdbreader, args.run_number, timestamp=mid_run_timestamp)
    if ctp_scalers is None:
       print(f"ERROR: Cannot retrive scalers for run number {args.run_number}")
       exit (1)

    # retrieve the GRPHCIF object (using mid-run timestamp)
    grplhcif = retrieve_GRPLHCIF(ccdbreader, int(mid_run_timestamp))

    # determine some fundamental physics quantities
    eCM = grplhcif.getSqrtS()
    # The beams are kept in the LHC order of GRPLHCIF: beam 1 circulates clockwise and moves towards
    # the C side (-z) at ALICE, beam 2 circulates anticlockwise and moves towards the A side (+z).
    # GRPLHCIF holds beam 1 in its BeamC slot and beam 2 in its BeamA slot.
    # The collision system is named (beam 1)(beam 2) and the energies are passed as -e1/-e2;
    # o2dpg_sim_workflow.py translates this order to the one of the generator.
    e1 = grplhcif.getBeamEnergyPerNucleonInGeV(o2.constants.lhc.BeamDirection.BeamC)
    e2 = grplhcif.getBeamEnergyPerNucleonInGeV(o2.constants.lhc.BeamDirection.BeamA)
    Z1 = grplhcif.getAtomicNumberB1()
    Z2 = grplhcif.getAtomicNumberB2()

    # determine collision system and energy
    print ("Determined eCM ", eCM)
    print ("Determined e1 (energy per nucleon of LHC beam 1, moving in -z) ", e1)
    print ("Determined e2 (energy per nucleon of LHC beam 2, moving in +z) ", e2)
    print ("Determined atomic number Z1 of LHC beam 1 ", Z1)
    print ("Determined atomic number Z2 of LHC beam 2 ", Z2)
    ColSystem = ""
    # name: (Z of LHC beam 1, Z of LHC beam 2)
    col_systems = {
        "pp": (1, 1),
        "pO": (1, 8),
        "Op": (8, 1),
        "OO": (8, 8),
        "NeNe": (10, 10),
        "PbPb": (82, 82)
    }
    # check if we have a known collision system
    for system, (z1, z2) in col_systems.items():
        if Z1 == z1 and Z2 == z2:
            ColSystem = system
            break
    if ColSystem == "":
        print(f"ERROR: Unknown collision system for Z1={Z1}, Z2={Z2}. Check the GRPLHCIF object.")
        exit(1)

    print ("Collision system ", ColSystem)

    # how to read the raw CTP counting rate in this run, and where the collisions actually end
    raw_rate_at, ctp_source = make_CTP_raw_rate_source(args.run_number, mid_run_timestamp, ColSystem)
    print("Reading the CTP rate from source " + ctp_source)
    collisions_end = determine_last_collision_time(raw_rate_at, ctp_scalers, run_end)
    if collisions_end < run_end:
       print(f"Adjusting end-of-run from {run_end} to {collisions_end}: the CTP counted no "
             f"collisions over the last {(run_end - collisions_end)/1000.:.1f} s of this run")
       run_end = collisions_end
       mid_run_timestamp = (effective_run_start + run_end) // 2

    # possibly overwrite the orbitsPerTF with some external choices
    if args.orbitsPerTF!="":
       # we actually need the interaction rate for this calculation
       # let's use the one provided from IR.txt (async reco) as quick way to make the decision
       run_rate, _ = retrieve_MinBias_CTPScaler_Rate(raw_rate_at, mid_run_timestamp, args.trig_eff, grplhcif.getBunchFilling().getNBunches(), ColSystem, eCM, args.run_number)
       determined_orbits = parse_orbits_per_tf(args.orbitsPerTF, run_rate)
       if determined_orbits != -1:
         print("Adjusting orbitsPerTF from " + str(GLOparams["OrbitsPerTF"]) + " to " + str(determined_orbits))
         GLOparams["OrbitsPerTF"] = determined_orbits
         # the ramp-up shift must be a multiple of the final orbitsPerTF
         effective_run_start, effective_first_orbit = anchor_origin(run_start, GLOparams["FirstOrbit"], GLOparams["OrbitsPerTF"], ITS_rampup, args.timeframeID != -1)
         mid_run_timestamp = (effective_run_start + run_end) // 2

    if args.anchoring_only:
       n_bunches = grplhcif.getBunchFilling().getNBunches()
       times = [int(t) for t in args.rate_at.split(",") if t.strip()] if args.rate_at else default_rate_times(effective_run_start, run_end)
       rate_at = lambda ts: retrieve_MinBias_CTPScaler_Rate(raw_rate_at, ts, args.trig_eff, n_bunches, ColSystem, eCM, args.run_number)
       record = anchoring_record(args.run_number, run_start, GLOparams["EOR"], effective_run_start, run_end, GLOparams,
                                 effective_first_orbit, ColSystem, eCM, e1, e2, n_bunches,
                                 retrieve_field(ccdbreader, int(mid_run_timestamp)), rate_series(times, rate_at))
       record["ctp_source"] = ctp_source
       with open(args.anchoring_only, "w") as f:
          json.dump(record, f, indent=1)
       print(f"Anchoring of run {args.run_number} written to {args.anchoring_only}")
       return 0

    # determine timestamp, and production offset for the final MC job to run
    timestamp = 0
    prod_offset = 0
    if args.timeframeID != -1:
      # an explicit timeframe comes from data: it exists even past the recorded end of run,
      # and its interaction rate is read at the last time the CTP counted collisions
      timestamp = determine_timestamp_from_timeframeID(effective_run_start, GLOparams["EOR"], args.timeframeID, GLOparams["OrbitsPerTF"])
      timestamp = conditions_timestamp(timestamp, GLOparams["EOR"])
      prod_offset = args.timeframeID
    else:
      timestamp, prod_offset = determine_timestamp(effective_run_start, run_end, [args.split_id - 1, args.prod_split], args.cycle, args.tf, GLOparams["OrbitsPerTF"])

    # determine orbit corresponding to timestamp (mainly used in exclude_timestamp function)
    orbit = GLOparams["FirstOrbit"] + int((timestamp - GLOparams["SOR"]) / ( LHCOrbitMUS / 1000))

    # this is anchored to
    print ("Determined start-of-run to be: ", effective_run_start)
    print ("Determined first orbit to be: ", effective_first_orbit)
    print ("Determined end-of-run to be: ", run_end)
    print ("Determined timestamp to be : ", timestamp)
    print ("Determined offset to be : ", prod_offset)
    print ("SOR ", GLOparams["SOR"])
    print ("EOR ", GLOparams["EOR"])
    print ("TIM ", timestamp) # this timestamp
    print ("OS ", GLOparams["FirstOrbit"])
    print ("OE ", GLOparams["LastOrbit"])
    print ("TO ", orbit) # this orbit

    # check if timestamp is to be excluded
    job_is_exluded = exclude_timestamp(timestamp, orbit, args.run_number, args.run_span_file, GLOparams)
    # possibly invert the selection
    if args.invert_irframe_selection:
       job_is_exluded = not job_is_exluded

    forwardargs = " ".join([ a for a in args.forward if a != '--' ])
    # retrieve interaction rate
    rate = None
    ctp_local_rate_raw = None

    if args.ccdb_IRate == True:
       rate_time = rate_lookup_time(timestamp, effective_run_start, run_end, args.timeframeID != -1)
       rate, ctp_local_rate_raw = retrieve_MinBias_CTPScaler_Rate(raw_rate_at, rate_time, args.trig_eff, grplhcif.getBunchFilling().getNBunches(), ColSystem, eCM, args.run_number)

       # no collisions here, so nothing to simulate: treat it like any other excluded timestamp
       if rate == None and ctp_local_rate_raw == 0:
         job_is_exluded = True

       if rate != None:
         # if the rate calculation was successful we will use it, otherwise we fall back to some rate given as part
         # of args.forward
         # Regular expression pattern to match "interactioRate" followed by an integer
         pattern = r"-interactionRate\s+\d+"
         # Use re.sub() to replace the pattern with an empty string
         forwardargs = re.sub(pattern, " ", forwardargs)
         forwardargs += ' -interactionRate ' + str(int(rate))
       if ctp_local_rate_raw != None and ctp_local_rate_raw > 0:
         forwardargs += ' --ctp-scaler ' + str(ctp_local_rate_raw)

    # we finally pass forward to the unanchored MC workflow creation
    # NOTE: forwardargs can - in principle - contain some of the arguments that are appended here. 
    # However, the last passed argument wins, so they would be overwritten. If this should not happen, the option
    # needs to be handled as further below:
    energyarg = (" -eCM " + str(eCM)) if Z1 == Z2 else (" -e1 " + str(e1) + " -e2 " + str(e2))
    # -eA/-eB cannot be combined with -e1/-e2; the beam energies of the run are used instead
    if Z1 != Z2 and re.search(r'(?<!\S)-e[AB](?:\s+|=)\S+', forwardargs):
       print(f"WARNING: -eA/-eB are ignored for run {args.run_number} ({ColSystem}); the beam energies of the run are used")
       forwardargs = re.sub(r'(?<!\S)-e[AB](?:\s+|=)\S+', ' ', forwardargs)
    forwardargs += " -tf " + str(args.tf) + " --sor " + str(effective_run_start) + " --timestamp " + str(timestamp) + " --production-offset " + str(prod_offset) + " -run " + str(args.run_number) + " --run-anchored --first-orbit "       \
                   + str(effective_first_orbit) + " --orbitsPerTF " + str(GLOparams["OrbitsPerTF"]) + str(energyarg)
    # the following options can be overwritten/influenced from the outside
    user_col = re.search(r'(?<!\S)-col(?:\s+|=)(\S+)', forwardargs)
    if not user_col:
       forwardargs += ' -col ' + ColSystem
    elif Z1 != Z2 and user_col.group(1) != ColSystem:
       # for two different species the order in the name fixes the beam directions; it has to be the one of the run
       print(f"ERROR: -col {user_col.group(1)} was given, but run {args.run_number} is {ColSystem} "
             f"(first species = LHC beam 1). Remove -col or give -col {ColSystem}.")
       exit(1)
    if not '--readoutDets' in forwardargs:
       forwardargs += ' --readoutDets ' + GLOparams['detList']
    if not '-field' in forwardargs:
       forwardargs += ' -field ccdb '
    if not '-bcPatternFile' in forwardargs:
       forwardargs += ' -bcPatternFile ccdb '
    print ("forward args ", forwardargs)
    cmd = "${O2DPG_ROOT}/MC/bin/o2dpg_sim_workflow.py " + forwardargs

    if job_is_exluded:
      print ("TIMESTAMP IS EXCLUDED IN RUN")
    else:
      print ("Creating time-anchored workflow...")
      print ("Executing: " + cmd)
      try:
        cmd_list = shlex.split(os.path.expandvars(cmd))
        output = subprocess.check_output(cmd_list, text=True, stdin=subprocess.DEVNULL, timeout = 120)
        print (output)

        # when we get here, we can publish info about the production (optionally)
        if publishing_disabled():
          print("MCProdInfo publishing disabled by ALIEN_JDL_DISABLE_MCPRODINFO")
        elif args.publish_mcprodinfo == True or os.getenv("PUBLISH_MCPRODINFO") != None:
          prod_tag = os.getenv("ALIEN_JDL_LPMPRODUCTIONTAG")
          grid_user_name = os.getenv("JALIEN_USER")
          mcprod_ccdb_server = os.getenv("PUBLISH_MCPRODINFO_CCDBSERVER")
          if mcprod_ccdb_server == None:
            mcprod_ccdb_server = "https://alice-ccdb.cern.ch"
          if prod_tag != None and grid_user_name != None:
            info = MCProdInfo(LPMProductionTag = prod_tag,
                              Col = ColSystem,
                              IntRate =rate,
                              RunNumber = args.run_number,
                              OrbitsPerTF = GLOparams["OrbitsPerTF"],
                              McTag = os.getenv("ALIEN_JDL_PACKAGES"),
                              RecoTag = os.getenv("ALIEN_JDL_O2DPG_ASYNC_RECO_TAG") or None,
                              FirstOrbitMC = effective_first_orbit,
                              OutputDir = production_output_dir(os.getenv("ALIEN_JDL_OUTPUTDIR"), args.run_number),
                              MasterJobID = int(os.getenv("ALIEN_MASTERJOB_ID")) if (os.getenv("ALIEN_MASTERJOB_ID") or "").isdigit() else None)
            # a failure to publish is reported but does not stop the job
            try:
              r = publish_MCProdInfo(info, username = grid_user_name, ccdb_url = mcprod_ccdb_server, complete = True)
              if r is not None and not 200 <= r.status_code < 300:
                print(f"WARNING: MCProdInfo was not published (HTTP {r.status_code})")
            except Exception as e:
              print(f"WARNING: MCProdInfo was not published: {e}")
          else:
            print("No production tag or GRID user name known. Not publishing MCProdInfo")

      except subprocess.CalledProcessError as e:
        print(f"Command failed with return code {e.returncode}")
        print("Output:")
        print(e.output)
        return {}, {}

if __name__ == "__main__":
  sys.exit(main())
