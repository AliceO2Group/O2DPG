#!/usr/bin/env python3
"""
Prefetches the CCDB objects of an MC job into the local CCDB cache (ALICEO2_CCDB_LOCALCACHE).

The objects come from a list learned by a pilot run (JSON, version 1):

  {"version": 1, "pilot": "<tag>", "mc_not_after": 1764900000000,
   "objects": [{"path": "TPC/Calib/VDriftTgl", "pin": "anchor", "consumers": ["tpcreco"], "local": false}, ...]}

Each object is downloaded once, at the job's timestamp, or at the time given by its optional "time" field
("job", the default; "now"; or a timestamp in ms):
 - pin "anchor": created not after the anchor pin (ALIEN_JDL_CCDB_CONDITION_NOT_AFTER); no pin when there is none
 - pin "none":   created not after the MC snapshot time of the production: the list's "mc_not_after", which
                 ALIEN_JDL_CCDB_MC_NOT_AFTER overrides. Only paths on the allow-list may use "none"; any other
                 entry, and every "none" entry when there is no MC snapshot time, is fetched with "anchor".
"now" is the MC snapshot time when there is one, else the current time.

The workflow adds the entries it knows itself ("source": "workflow"), such as the TPC loopers models. They
replace list entries of the same path, keep their pin and host, and are not subject to the allow-list.
An entry with "headers": true also gets the header.json that CcdbApi::retrieveHeaders caches for a query at its
time. The fields "mc_not_after", "time", "host", "source" and "headers" are optional; an older O2DPG ignores them.

The tasks then read the objects from the cache, which they prefer over the server without checking validity
or the global ALICEO2_CCDB_CONDITION_NOT_AFTER. That global pin stays in place for objects not in the list.
Objects that the workflow writes into the cache itself are never downloaded. An object that does not exist at
its timestamp is a warning. The task has one time budget for all downloads; the first object that cannot be
fetched within it stops the task with exit code 3, so that a job without CCDB access ends early.
"""

import argparse
import fnmatch
import json
import os
import re
import shutil
import sys
import time

LIST_VERSION = 1
# the default of --condition-not-after in o2dpg_sim_workflow.py, which means "no pin"
NO_PIN = 3385078236000
PINS = ("anchor", "none")
TIMES = ("job", "now")
# the host the TPC loopers generator and the tpcdigi RunInfoV2 download use, whatever ALICEO2_CCDB_HOST says
FIXED_HOST = "http://alice-ccdb.cern.ch"
# the CCDB inputs of the TPC loopers generator (O2 GenTPCLoopersParam defaults)
LOOPERS_CCDB_KEYS = {"model_pairs": "ccdb://Users/m/mgiacalo/WGAN_ExtGenPair",
                     "model_compton": "ccdb://Users/m/mgiacalo/WGAN_ExtGenCompton",
                     "nclxrate": "ccdb://Users/m/mgiacalo/ClustersTrackRatio"}
DEFAULT_ALLOWLIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "ccdb_prefetch_allowlist.txt")
# exit codes
EXIT_BAD_LIST = 2
EXIT_FETCH_FAILED = 3
# LHC orbit duration in milliseconds
LHC_ORBIT_MS = 3564 * 10 * 1.e3 / 400.789e6

# task labels of reconstruction; QC reads what the task it checks used
RECO_LABELS = ("RECO", "AOD", "CALIB")
# tasks without such a label whose reads also shape the reconstruction
RECO_TASKS = ("geomprefetch",)


def workflow_local_paths(with_parallel_world, its_ideal):
  """The CCDB paths that o2dpg_sim_workflow.py writes into the local cache itself (geomprefetch, grpcreate)."""
  paths = {"GLO/Config/GRPECS", "GLO/Config/GRPMagField", "GLO/Config/GRPLHCIF", "GLO/Calib/MeanVertex",
           "GLO/Config/GeometryAligned", "MFT/Config/Geometry"}
  if its_ideal:
    paths.add("ITS/Config/Geometry")
  if not with_parallel_world:
    # ideal ITS alignment, downloaded at timestamp 1
    paths.add("ITS/Calib/Align")
  return paths


def load_list(filename):
  """Reads and validates a prefetch list. Raises ValueError with a readable message."""
  try:
    with open(filename) as f:
      data = json.load(f)
  except (OSError, json.JSONDecodeError) as e:
    raise ValueError(f"cannot read CCDB prefetch list {filename}: {e}")
  if not isinstance(data, dict):
    raise ValueError(f"CCDB prefetch list {filename} is not a JSON object")
  if data.get("version") != LIST_VERSION:
    raise ValueError(f"CCDB prefetch list {filename} has version {data.get('version')}, expected {LIST_VERSION}")
  objects = data.get("objects")
  if not isinstance(objects, list):
    raise ValueError(f"CCDB prefetch list {filename} has no list of objects")
  for i, o in enumerate(objects):
    if not isinstance(o, dict) or not isinstance(o.get("path"), str) or not o["path"].strip("/"):
      raise ValueError(f"CCDB prefetch list {filename}: object {i} has no path")
    if o.get("pin") not in PINS:
      raise ValueError(f"CCDB prefetch list {filename}: object {o['path']} has pin {o.get('pin')!r}, expected one of {PINS}")
    t = o.get("time", "job")
    if t not in TIMES and not (isinstance(t, int) and not isinstance(t, bool) and t > 0):
      raise ValueError(f"CCDB prefetch list {filename}: object {o['path']} has time {t!r}, expected one of {TIMES} or a timestamp")
  mc = data.get("mc_not_after")
  if mc is not None and not (isinstance(mc, int) and not isinstance(mc, bool) and mc > 0):
    raise ValueError(f"CCDB prefetch list {filename} has mc_not_after {mc!r}, expected a timestamp in ms")
  return data


def load_allowlist(filename):
  """The path patterns that may use pin 'none': one glob per line, '#' starts a comment."""
  patterns = []
  with open(filename) as f:
    for line in f:
      line = line.split("#", 1)[0].strip()
      if line:
        patterns.append(line.strip("/"))
  return patterns


def allowed_unpinned(path, allowlist):
  """True when the path matches a pattern of the allow-list."""
  return any(fnmatch.fnmatchcase(path, p) for p in allowlist)


def loopers_entries(confkeys):
  """
  The prefetch entries for the CCDB inputs of the TPC loopers generator, from the values in the given configKey
  strings (later ones win), else the O2 defaults; None when the loopers are vetoed. Also returns the configKey
  string that sets all three keys explicitly, so that the generator reads what was prefetched.
  """
  values = dict(LOOPERS_CCDB_KEYS)
  for confkey in confkeys:
    for kv in (confkey or "").split(";"):
      key, _, value = kv.strip().partition("=")
      key = key.strip()
      if key == "GenTPCLoopers.loopersVeto" and value.strip().lower() in ("true", "1"):
        return None, ""
      if key.startswith("GenTPCLoopers.") and key.split(".", 1)[1] in values:
        values[key.split(".", 1)[1]] = value.strip()
  entries = []
  for value in values.values():
    if value.startswith("ccdb://"):
      path = value[len("ccdb://"):]
      # as in O2 Generator.cxx: a file name in the path is dropped
      if ".onnx" in path:
        path = path[:path.rfind("/")]
      entries.append({"path": path.strip("/"), "pin": "none", "time": "now", "host": FIXED_HOST,
                      "consumers": ["sgnsim"], "source": "workflow"})
  return entries, ";".join(f"GenTPCLoopers.{k}={v}" for k, v in values.items())


def workflow_entries(run, with_tpc):
  """The other entries the workflow knows from its own downloads and header reads."""
  # RCT/Info/RunInformation carries its content in headers, read at the run number (getRunDuration)
  entries = [{"path": "RCT/Info/RunInformation", "pin": "anchor", "time": int(run), "headers": True,
              "consumers": ["header reads"], "source": "workflow"}]
  if with_tpc:
    entries.append({"path": "TPC/Config/RunInfoV2", "pin": "anchor", "host": FIXED_HOST, "consumers": ["tpcdigi"],
                    "source": "workflow"})
  return entries


def add_workflow_entries(data, entries):
  """The list with the workflow's entries added; they replace list entries of the same cache path."""
  paths = {split_metadata(e["path"])[0] for e in entries}
  objects = [o for o in data["objects"] if split_metadata(o["path"])[0] not in paths]
  return dict(data, objects=objects + list(entries))


def split_metadata(path):
  """Splits 'CTP/Calib/Scalers/runNumber=559348' into ('CTP/Calib/Scalers', {'runNumber': '559348'})."""
  parts = [p for p in path.strip("/").split("/") if p]
  metadata = {}
  while parts and "=" in parts[-1]:
    key, value = parts.pop().split("=", 1)
    metadata[key] = value
  return "/".join(parts), dict(reversed(list(metadata.items())))


def parse_remappings(remap):
  """Parses the --condition-remap syntax 'url=path1,path2;url2=path3' into {path: url}."""
  result = {}
  if not remap:
    return result
  for block in remap.split(";"):
    if not block.strip():
      continue
    # the url can contain '=' only in a query, which CCDB urls do not have
    m = re.match(r"^((?:https?|file)://[^=]+)=(.*)$", block.strip())
    if not m:
      raise ValueError(f"cannot parse CCDB remapping {block!r}")
    for p in m.group(2).split(","):
      if p.strip():
        result[p.strip().strip("/")] = m.group(1)
  return result


def not_after_for(pin, anchor_not_after, mc_not_after):
  """The created-not-after timestamp for a pin, or None for no pin."""
  if pin == "anchor":
    if anchor_not_after is None or int(anchor_not_after) <= 0 or int(anchor_not_after) == NO_PIN:
      return None
    return int(anchor_not_after)
  return int(mc_not_after) if mc_not_after else None


def effective_pin(entry, allowlist, mc_not_after):
  """The pin a list entry is fetched with, and a note when it differs from the list's pin."""
  if entry["pin"] != "none" or entry["source"] == "workflow":
    return entry["pin"], None
  if not allowed_unpinned(entry["path"], allowlist):
    return "anchor", "pin none overridden: path not on the allow-list"
  if not mc_not_after:
    return "anchor", "pin none overridden: no MC snapshot time (mc_not_after)"
  return "none", None


def make_plan(data, run, local_paths, remaps, anchor_not_after, mc_not_after, allowlist=(), now=None):
  """
  Turns the list into one download per cache path.
  Returns a list of dicts with path, metadata, pin, not_after, timestamp (None = the job's), host (None = default),
  action and notes.
  """
  merged = {}
  for o in data["objects"]:
    path, metadata = split_metadata(o["path"])
    notes = []
    if "runNumber" in metadata and str(metadata["runNumber"]) != str(run):
      notes.append(f"runNumber {metadata['runNumber']} -> {run}")
      metadata["runNumber"] = str(run)
    entry = merged.get(path)
    if entry is None:
      merged[path] = {"path": path, "metadata": metadata, "pin": o["pin"], "notes": notes,
                      "consumers": list(o.get("consumers", [])), "time": o.get("time", "job"),
                      "fixed_host": o.get("host"), "source": o.get("source", "list"), "headers": bool(o.get("headers"))}
      continue
    # the cache holds one file per path: merge, keeping the metadata and the reconstruction pin
    if metadata and not entry["metadata"]:
      entry["metadata"] = metadata
    if o["pin"] == "anchor" and entry["pin"] != "anchor":
      entry["pin"] = "anchor"
    entry["notes"] += notes
    entry["consumers"] += [c for c in o.get("consumers", []) if c not in entry["consumers"]]

  if now is None:
    now = int(time.time() * 1000)
  plan = []
  for path, entry in merged.items():
    entry["pin"], note = effective_pin(entry, allowlist, mc_not_after)
    if note:
      entry["notes"].append(note)
    entry["not_after"] = not_after_for(entry["pin"], anchor_not_after, mc_not_after)
    t = entry.pop("time")
    entry["timestamp"] = None if t == "job" else (mc_not_after or now) if t == "now" else int(t)
    entry["host"] = None
    fixed_host = entry.pop("fixed_host")
    if path in local_paths:
      entry["action"] = "skip-local"
    elif fixed_host:
      entry["action"] = "fetch"
      entry["host"] = fixed_host
    elif path in remaps and remaps[path].startswith("file://"):
      entry["action"] = "skip-file-remap"
    else:
      entry["action"] = "fetch"
      entry["host"] = remaps.get(path)
    plan.append(entry)
  return plan


def pin_label_conflicts(data, task_labels, allowlist):
  """
  Allow-listed entries with pin 'none' that a reconstruction task or geomprefetch reads (by the workflow's task
  labels). task_labels maps task names without the timeframe suffix to their labels.
  """
  conflicts = []
  for o in data["objects"]:
    if o.get("pin") != "none" or o.get("source") == "workflow" or not allowed_unpinned(split_metadata(o["path"])[0], allowlist):
      continue
    readers = [c for c in o.get("consumers", []) if re.sub(r"_?\d+$", "", c) in RECO_TASKS
               or any(l in RECO_LABELS for l in task_labels.get(re.sub(r"_?\d+$", "", c), []))]
    if readers:
      conflicts.append((o["path"], readers))
  return conflicts


def validity_warning(valid_until, span_start, span_end):
  """A message when an object's validity ends inside the job's time span, else None."""
  if valid_until is None:
    return None
  if span_start <= valid_until < span_end:
    return f"validity ends at {valid_until}, inside the job span [{span_start}, {span_end}]"
  return None


def write_path(*parts):
  """A file path whose directory exists."""
  path = os.path.join(*parts)
  os.makedirs(os.path.dirname(path), exist_ok=True)
  return path


def fmt_time(ms):
  return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ms / 1000.)) + " UTC"


def object_missing(host, path, metadata, timestamp, not_after, timeout=10):
  """True when the server answers that there is no such object; False when it has one or cannot be asked."""
  import requests
  url = host.rstrip("/") + "/" + path + "/" + str(timestamp) + "".join(f"/{k}={v}" for k, v in metadata.items())
  headers = {"If-Not-After": str(not_after)} if not_after else {}
  try:
    r = requests.head(url, headers=headers, allow_redirects=False, timeout=timeout)
  except requests.RequestException:
    return False
  return r.status_code == 404


class Fetcher:
  """Downloads with the O2 CcdbApi, so that the files carry the same metadata as the task's own snapshots."""

  def __init__(self):
    from ROOT import o2, std
    self.o2 = o2
    self.std = std
    self.apis = {}

  def api(self, host):
    if host not in self.apis:
      a = self.o2.ccdb.CcdbApi()
      a.init(host)
      self.apis[host] = a
    return self.apis[host]

  def fetch(self, host, path, metadata, timestamp, not_after, targetdir):
    """Returns the response headers, or None when the download failed."""
    md = self.std.map("std::string", "std::string")()
    for k, v in metadata.items():
      md[k] = v
    na = str(not_after) if not_after else ""
    headers = self.std.map("std::string", "std::string")()
    try:
      ok = self.api(host).retrieveBlob(path, targetdir, md, timestamp, True, "snapshot.root", na, "", headers)
    except TypeError:
      # O2 before October 2025 has no headers argument: read them from the file's metadata instead
      ok = self.api(host).retrieveBlob(path, targetdir, md, timestamp, True, "snapshot.root", na, "")
      if ok:
        from ROOT import TFile
        f = TFile.Open(os.path.join(targetdir, path, "snapshot.root"))
        meta = self.o2.ccdb.CcdbApi.retrieveMetaInfo(f)
        headers = meta if meta else headers
    if not ok:
      return None
    return {str(kv.first): str(kv.second) for kv in headers}


def run_prefetch(plan, cache, default_host, timestamp, span_end, budget, backoff, fetcher=None, sleep=time.sleep, clock=time.monotonic):
  """Executes the plan within one time budget in seconds. Returns (results, exit code)."""
  if fetcher is None:
    fetcher = Fetcher()
  deadline = clock() + budget
  tmpdir = os.path.join(cache, ".ccdbprefetch-tmp")
  results = []
  failed = False
  for entry in plan:
    res = dict(entry)
    if failed:
      res["status"] = "not-attempted"
      results.append(res)
      continue
    if entry["action"] != "fetch":
      res["status"] = entry["action"]
      results.append(res)
      continue
    host = entry["host"] or default_host
    res["host"] = host
    ts = entry["timestamp"] or timestamp
    status = None
    attempt = 0
    while status is None:
      if attempt > 0:
        delay = min(backoff * (3 ** (attempt - 1)), deadline - clock())
        if delay <= 0:
          break
        print(f"  retry {attempt} for {entry['path']} in {delay:.0f} s", flush=True)
        sleep(delay)
      attempt += 1
      shutil.rmtree(tmpdir, ignore_errors=True)
      headers = fetcher.fetch(host, entry["path"], entry["metadata"], ts, entry["not_after"], tmpdir)
      if headers is not None:
        src = os.path.join(tmpdir, entry["path"], "snapshot.root")
        dst_dir = os.path.join(cache, entry["path"])
        os.makedirs(dst_dir, exist_ok=True)
        os.replace(src, os.path.join(dst_dir, "snapshot.root"))
        res["bytes"] = os.path.getsize(os.path.join(dst_dir, "snapshot.root"))
        res["etag"] = headers.get("ETag", "").strip('"')
        if headers.get("Redirect"):
          res["redirect"] = headers["Redirect"]
        for key in ("Valid-From", "Valid-Until", "Created"):
          try:
            res[key] = int(headers[key])
          except (KeyError, ValueError):
            res[key] = None
        if entry.get("headers"):
          # what CcdbApi::retrieveHeaders caches for a query at this time, for objects whose content is in headers
          with open(write_path(cache, entry["path"], str(ts), "header.json"), "w") as f:
            json.dump(headers, f)
        warning = validity_warning(res["Valid-Until"], timestamp, span_end) if not entry["timestamp"] else None
        if warning:
          res["warning"] = warning
        status = "fetched"
      elif object_missing(host, entry["path"], entry["metadata"], ts, entry["not_after"], timeout=max(1, min(10, deadline - clock()))):
        status = "missing"
      elif clock() >= deadline:
        break
    shutil.rmtree(tmpdir, ignore_errors=True)
    res["status"] = status or "failed"
    failed = res["status"] == "failed"
    results.append(res)
  return results, (EXIT_FETCH_FAILED if failed else 0)


def print_report(results, timestamp, span_end, walltime):
  print(f"CCDB prefetch at timestamp {timestamp} ({fmt_time(timestamp)}), job span ends {span_end}")
  print(f"{'status':<16} {'pin':<6} {'not-after':<14} {'bytes':>10}  path")
  total = 0
  for r in results:
    na = str(r["not_after"]) if r.get("not_after") else "-"
    size = r.get("bytes", 0)
    total += size
    extra = []
    if r["metadata"]:
      extra.append(",".join(f"{k}={v}" for k, v in r["metadata"].items()))
    if r.get("host"):
      extra.append(f"from {r['host']}")
    if r.get("timestamp"):
      extra.append(f"at {r['timestamp']}")
    if r.get("redirect"):
      extra.append(f"redirect to {r['redirect']}")
    extra += r.get("notes", [])
    print(f"{r['status']:<16} {r['pin']:<6} {na:<14} {size:>10}  {r['path']}" + (f"  [{'; '.join(extra)}]" if extra else ""))
  for r in results:
    if r["status"] == "missing":
      print(f"WARNING: {r['path']} does not exist at timestamp {r.get('timestamp') or timestamp}; the tasks that need it will query CCDB themselves")
    if r.get("warning"):
      print(f"WARNING: {r['path']}: {r['warning']}")
  for r in results:
    if r["status"] == "failed":
      print(f"ERROR: could not fetch {r['path']} from {r['host']} within the time budget; the CCDB is unreachable or failing", file=sys.stderr)
  counts = {}
  for r in results:
    counts[r["status"]] = counts.get(r["status"], 0) + 1
  print(f"CCDB prefetch summary: {counts}, {total} bytes in {walltime:.1f} s")


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--list", required=True, help="the prefetch list (JSON)")
  parser.add_argument("--timestamp", required=True, type=int, help="the job's timestamp in ms")
  parser.add_argument("--span-ms", type=int, default=0, help="duration of the job's timeframes in ms (for the validity diagnostic)")
  parser.add_argument("--run", required=True, type=int, help="the job's run number (rewrites runNumber metadata)")
  parser.add_argument("--anchor-not-after", type=int, default=None, help="the anchor pin; omitted means no pin")
  parser.add_argument("--mc-not-after", type=int, default=None, help="the MC snapshot time; overrides the list's mc_not_after")
  parser.add_argument("--allowlist", default=DEFAULT_ALLOWLIST, help="the paths that may use pin 'none' (one glob per line)")
  parser.add_argument("--local", default="", help="comma-separated paths the workflow writes into the cache itself")
  parser.add_argument("--remap", default=os.environ.get("ALIEN_JDL_REMAPPINGS", ""), help="CCDB remappings (--condition-remap syntax)")
  parser.add_argument("--host", default=os.environ.get("ALICEO2_CCDB_HOST", "http://alice-ccdb.cern.ch"), help="CCDB server")
  parser.add_argument("--cache", default=os.environ.get("ALICEO2_CCDB_LOCALCACHE"), help="the local CCDB cache")
  parser.add_argument("--budget", type=float, default=600., help="time budget in s for all downloads, retries included")
  parser.add_argument("--backoff", type=float, default=5., help="first retry delay in s; tripled at each retry")
  parser.add_argument("--report", default="ccdbprefetch_report.json", help="JSON report of what was fetched")
  args = parser.parse_args(argv)

  if not args.cache:
    print("ERROR: no local CCDB cache given (--cache or ALICEO2_CCDB_LOCALCACHE)", file=sys.stderr)
    return EXIT_BAD_LIST
  try:
    data = load_list(args.list)
    remaps = parse_remappings(args.remap)
    allowlist = load_allowlist(args.allowlist)
  except OSError as e:
    print(f"ERROR: cannot read the allow-list: {e}", file=sys.stderr)
    return EXIT_BAD_LIST
  except ValueError as e:
    print(f"ERROR: {e}", file=sys.stderr)
    return EXIT_BAD_LIST
  mc_not_after = args.mc_not_after or data.get("mc_not_after")
  local = {p.strip("/") for p in args.local.split(",") if p.strip()}
  plan = make_plan(data, args.run, local, remaps, args.anchor_not_after, mc_not_after, allowlist)
  print(f"CCDB prefetch list {args.list} (pilot {data.get('pilot')}): {len(data['objects'])} entries, {len(plan)} cache paths")
  print(f"anchor pin: {args.anchor_not_after or 'none'}; MC snapshot time: "
        + (f"{mc_not_after} ({fmt_time(mc_not_after)})" if mc_not_after else "none, so list entries with pin none use the anchor pin")
        + f"; allow-list {args.allowlist}: {len(allowlist)} patterns", flush=True)

  cache = os.path.abspath(args.cache)
  # the CcdbApi must not serve existing snapshots instead of downloading
  os.environ.pop("ALICEO2_CCDB_LOCALCACHE", None)
  os.environ.pop("IGNORE_VALIDITYCHECK_OF_CCDB_LOCALCACHE", None)
  span_end = args.timestamp + args.span_ms
  start = time.time()
  results, rc = run_prefetch(plan, cache, args.host, args.timestamp, span_end, args.budget, args.backoff)
  walltime = time.time() - start
  print_report(results, args.timestamp, span_end, walltime)
  if args.report:
    with open(args.report, "w") as f:
      json.dump({"timestamp": args.timestamp, "span_end": span_end, "walltime_s": walltime,
                 "mc_not_after": mc_not_after, "anchor_not_after": args.anchor_not_after, "objects": results}, f, indent=1)
  if rc != 0:
    print(f"ERROR: CCDB prefetch failed; exiting with {rc} so that the job stops early", file=sys.stderr)
  return rc


if __name__ == "__main__":
  sys.exit(main())
