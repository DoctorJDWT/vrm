"""Compare like-numbered, like-focused rounds of the G7 FPS standard."""
import argparse
import json
from pathlib import Path
import re
import statistics

ROLES = ("Center", "Left", "Right", "Monitor 4", "Monitor 5", "Monitor 6")


def monitor_rounds(path):
    rounds = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if match := re.match(r"Round (\d+): [45] moving side windows, (center|side) app foreground\.", line):
            rounds.append({"number": int(match[1]), "foreground": "Center" if match[2] == "center" else "Left",
                           "scores": [], "result": "measured"})
        elif "lacks complete readable markers:" in line and rounds:
            rounds[-1].setdefault("incomplete_markers", []).append(line)
        elif line.startswith("Inconclusive round:") and rounds:
            rounds[-1]["result"] = "inconclusive"
        elif line.startswith("Strict refresh check:") and rounds:
            rounds[-1]["strict"] = line.split(": ", 1)[1].rstrip(".")
        elif line.startswith("Center 150 FPS floor:") and rounds:
            rounds[-1]["floor"] = line.split(": ", 1)[1].split()[0]
        elif "physical-output unique ids/s:" in line.lower() and rounds:
            role = ROLES[int(line.split()[1])] if line.startswith("Side ") else "Center"
            match = re.search(r"physical-output unique IDs/s: min ([\d.]+), median ([\d.]+), max ([\d.]+); "
                              r"(\d+) missing IDs, .*?longest output gap ([\d.]+) ms", line, re.I)
            if not match:
                raise ValueError(f"Unknown output measurement: {line}")
            minimum, median, maximum, skipped, gap = match.groups()
            rounds[-1]["scores"].append(dict(role=role, min_fps=float(minimum), median_fps=float(median),
                                             max_fps=float(maximum), skipped_ids=int(skipped), longest_gap_ms=float(gap)))
    return rounds


def compare(mode, rounds, reference):
    for current in rounds:
        prior = next((r for r in reference if r["number"] == current["number"]
                      and r["foreground"] == current["foreground"]), None)
        print(f"{mode} round {current['number']}, foreground {current['foreground']}: {current['result']}")
        if "floor" in current:
            print(f"  150 FPS floor: {current['floor']}; strict refresh: {current['strict']}.")
            if (current.get("strict") == "inconclusive" or prior and prior.get("strict") == "inconclusive"):
                print("  Observer coverage limits strict loss comparisons. Deltas below are observed counts.")
        if (current["result"] == "inconclusive" or current.get("incomplete_markers") or not prior
                or prior["result"] == "inconclusive" or prior.get("incomplete_markers")):
            print("  No qualified matching comparison.")
            continue
        scores = {s["role"]: s for s in current["scores"]}
        previous = {s["role"]: s for s in prior["scores"]}
        roles = ROLES if mode == "six" else ROLES[:5]
        if set(scores) != set(roles) or set(previous) != set(roles):
            raise ValueError(f"Expected {len(roles)} measured roles.")
        print("  Role       Median FPS (delta)   Minimum FPS (delta)   Skipped IDs (delta)")
        for role in roles:
            now, old = scores[role], previous[role]
            print(f"  {role:9}  {now['median_fps']:6.1f} ({now['median_fps']-old['median_fps']:+5.1f})"
                  f"       {now['min_fps']:6.1f} ({now['min_fps']-old['min_fps']:+5.1f})"
                  f"       {now['skipped_ids']:5d} ({now['skipped_ids']-old['skipped_ids']:+d})")
    matched = {(r["number"], r["foreground"]) for r in rounds}
    prior_matched = {(r["number"], r["foreground"]) for r in reference}
    if (mode == "six" and rounds and reference and matched == prior_matched
            and len(matched) == len(rounds) == len(reference)
            and all(r["result"] == "measured" and not r.get("incomplete_markers") and len(r["scores"]) == 6
                    and {s["role"] for s in r["scores"]} == set(ROLES)
                    and r.get("floor") in ("met", "below") for r in [*rounds, *reference])):
        print("Six-monitor summary: median of round medians / worst interval in FPS, previous -> current")
        for role in ROLES:
            def summary(trials):
                samples = [s for r in trials for s in r["scores"] if s["role"] == role]
                return statistics.median(s["median_fps"] for s in samples), min(s["min_fps"] for s in samples)
            old, now = summary(reference), summary(rounds)
            print(f"  {role:9} {old[0]:.1f} / {old[1]:.1f} -> {now[0]:.1f} / {now[1]:.1f}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="A completed fps-standard run folder.")
    parser.add_argument("--reference", type=Path, default=Path(__file__).with_name("fps-reference.json"))
    args = parser.parse_args()
    reference = json.loads(args.reference.read_text(encoding="utf-8"))
    setup = json.loads((args.folder / "setup.json").read_text(encoding="utf-8"))
    if setup["protocol"] != reference["setup"]["protocol"] or setup["layout_sha256"] != reference["setup"]["layout_sha256"]:
        raise ValueError("Protocol or layout differs from the reference.")
    for key in ("gpu_driver", "windows", "python"):
        if setup[key] != reference["setup"][key]:
            print(f"Configuration changed: {key}: {reference['setup'][key]} -> {setup[key]}")
    if setup.get("profile_center_selection", False) != reference["setup"].get("profile_center_selection", False):
        print("Center selection instrumentation differs from the reference.")
    for key, digest in setup["settings_sha256"].items():
        if digest != reference["setup"]["settings_sha256"].get(key):
            print(f"Configuration changed: {key}")
    measured = False
    for mode in ("six", "window", "monitor"):
        path = args.folder / ("window/summary.json" if mode == "window" else f"{mode}-verification.log")
        if path.exists():
            if mode == "window":
                data = json.loads(path.read_text(encoding="utf-8"))
                if data["protocol"] != "window-fps-v1":
                    raise ValueError("Expected the window-fps-v1 protocol.")
                rounds = data["rounds"]
            else:
                rounds = monitor_rounds(path)
            if [r["number"] for r in rounds] != [1, 2, 3]:
                raise ValueError(f"Incomplete {mode} run in {path}")
            compare(mode, rounds, reference[mode])
            measured = True
    if not measured:
        parser.error("No standard measurement files found in that folder.")


if __name__ == "__main__":
    main()
