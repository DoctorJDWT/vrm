"""Alternate six-monitor projector builds and report candidate-minus-baseline differences."""
import hashlib
import json
from pathlib import Path
import re
import statistics

from compare_fps import ROLES, monitor_rounds
from verify import EXE as PRODUCER


def binary_hashes(exe):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (exe, exe.with_suffix(".dll"))}


def read_arm(folder, expected, profile):
    path = folder / "six-verification.log"
    log = path.read_text(encoding="utf-8")
    observed = dict(re.findall(r"^([\w.]+) SHA256 ([0-9a-f]{64})$", log, re.M))
    if observed != expected:
        raise RuntimeError(f"Verifier binary hashes do not match the selected build or producer. See {path}")
    if profile and "Center selection:" not in (folder / "six-projector.log").read_text(encoding="utf-8"):
        raise RuntimeError(f"No Center selection instrumentation from the selected build. See {folder}")
    rounds = monitor_rounds(path)
    if len(rounds) != 1 or rounds[0]["number"] != 1 or rounds[0]["foreground"] != "Left":
        raise RuntimeError(f"Expected one Left-focused round. See {path}")
    trial = rounds[0]
    trial["incomplete_markers"] = re.findall(r"^(?:Paired comparison|Measurement) lacks complete readable markers: (.+)\.$", log, re.M)
    latency = re.search(r"^Source Present call to desktop update: p50 ([\d.]+) ms, p95 ([\d.]+) ms", log, re.M)
    if latency:
        trial["latency_p50_ms"], trial["latency_p95_ms"] = map(float, latency.groups())
    return trial


def metrics(trial):
    if trial["result"] != "measured" or trial.get("incomplete_markers") or trial.get("floor") not in ("met", "below"):
        return {}
    scores = {s["role"]: s for s in trial["scores"]}
    if len(trial["scores"]) != len(ROLES) or scores.keys() != set(ROLES):
        return {}
    result = {f"{role} median FPS": scores[role]["median_fps"] for role in ROLES}
    result["Center minimum FPS"] = scores["Center"]["min_fps"]
    result["Center longest output gap (ms)"] = scores["Center"]["longest_gap_ms"]
    result["Worst side output gap (ms)"] = max(scores[role]["longest_gap_ms"] for role in ROLES[1:])
    for key in ("latency_p50_ms", "latency_p95_ms"):
        if key in trial:
            result[key] = trial[key]
    return result


def report_pairs(pairs):
    deltas = {}
    for number, pair in enumerate(pairs, 1):
        print(f"Pair {number} ({' then '.join(pair['order'])})")
        if not all(arm in pair for arm in ("baseline", "candidate")):
            print("  Incomplete pair.")
            continue
        base, candidate = pair["baseline"], pair["candidate"]
        for side, result in (("baseline", base), ("candidate", candidate)):
            print(f"  {side}: floor {result.get('floor', 'inconclusive')}, "
                  f"strict {result.get('strict', 'inconclusive')}")
        old, new = metrics(base), metrics(candidate)
        if not old or not new:
            print("  Incomplete measurement. Excluded from paired deltas.")
            continue
        for name, value in old.items():
            if name in new:
                delta = new[name] - value
                deltas.setdefault(name, []).append(delta)
                print(f"  {name}: {value:.2f} -> {new[name]:.2f} ({delta:+.2f})")
    print("Candidate minus baseline across pairs. SD is the sample standard deviation of paired differences.")
    for name, values in deltas.items():
        sd = f"{statistics.stdev(values):.2f}" if len(values) > 1 else "n/a"
        print(f"  {name}: n={len(values)}, median {statistics.median(values):+.2f}, "
              f"range [{min(values):+.2f}, {max(values):+.2f}], SD {sd}")


def run_pairs(folder, baseline, candidate, count, profile, env, measure, describe_setup):
    builds = {"baseline": baseline.resolve(strict=True), "candidate": candidate.resolve(strict=True)}
    if any(exe.name.lower() != "vrm.exe" for exe in builds.values()):
        raise ValueError("Use a complete Release build's Vrm.exe for each arm.")
    identities = {arm: binary_hashes(exe) for arm, exe in builds.items()}
    producer = binary_hashes(PRODUCER)
    setup = json.loads((folder / "setup.json").read_text(encoding="utf-8"))
    pairs = []
    metadata = {"builds": {arm: {"path": str(exe), "sha256": identities[arm]} for arm, exe in builds.items()},
                "producer_sha256": producer, "profile_center_selection": profile, "requested_pairs": count,
                "pairs": pairs}
    path = folder / "pairs.json"
    def save():
        partial = path.with_suffix(".tmp")
        partial.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        partial.replace(path)
    save()
    status = 0
    for index in range(count):
        order = ["baseline", "candidate"] if index % 2 == 0 else ["candidate", "baseline"]
        pair = {"order": order}
        pairs.append(pair)
        for arm in order:
            if describe_setup() != setup:
                raise RuntimeError("Workstation setup changed during paired measurement.")
            leg = folder / f"pair-{index+1:02d}-{arm}"
            leg.mkdir()
            print(f"Pair {index+1}/{count}, {arm}: {builds[arm]} ({identities[arm]['Vrm.dll']})", flush=True)
            leg_env = {**env, "VRM_BENCH_PAIRED_PROJECTOR": str(builds[arm]), "VRM_BENCH_PAIRED_ROUND": "1",
                       "VRM_PROFILE_CENTER_SELECTION": "1" if profile else "0"}
            code = measure("six", leg, leg_env)
            if describe_setup() != setup:
                raise RuntimeError("Workstation setup changed during paired measurement.")
            trial = read_arm(leg, {**identities[arm], **producer}, profile)
            trial["exit_code"] = code
            pair[arm] = trial
            save()
            # A Center floor pass alone does not qualify a six-pane comparison.
            status = max(status, code, int(not bool(metrics(trial))))
    report_pairs(pairs)
    return status


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Replay the summary of a paired six-monitor measurement.")
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    report_pairs(json.loads((args.folder / "pairs.json").read_text(encoding="utf-8"))["pairs"])
