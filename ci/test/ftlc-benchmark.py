#!/usr/bin/env python3
import csv
import os
import platform
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

TARGETS = os.environ["TARGETS"].split()
COMPILERS = {"ftlc": "./ftlc", "clang": "clang++-21", "gcc": "g++-15"}
FLAGS = ("O0", "O1", "O2", "O3", "Os")
TRIALS = int(os.environ.get("TRIALS", "3"))
SCENARIOS = ("clean", "validation.cpp", "validation.h")
RESULTS = Path("results")
JOBS = "3"


def build_once(build, scenario, write):
    log = build / ".ninja_log"
    offset = log.stat().st_size if log.exists() else 0
    rss_log = build / "link-rss"
    rss_log.write_text("")
    timing = build / "time"
    command = ["/usr/bin/time", "-o", timing, "-f", "%e %M", "ninja", "-C", build, "-j", JOBS, "-k", "0", *TARGETS]
    process = subprocess.run(command)
    with log.open() as stream:
        stream.seek(offset)
        steps = {}
        for line in stream:
            if not line.startswith("#"):
                start, end, _, output, _ = line.rstrip().split("\t")
                steps[output] = (int(end) / 1000, (int(end) - int(start)) / 1000)
    rss = {}
    for line in rss_log.read_text().splitlines():
        match = re.search(r"^(\d+) .* -o bin/(\S+)", line)
        if match:
            rss[match[2]] = int(match[1])

    objects = [name for name in steps if name.endswith(".o")]
    if not process.returncode:
        if scenario == "validation.cpp" and (len(objects) != 1 or not objects[0].endswith("/validation.cpp.o")):
            raise RuntimeError(f"Unexpected objects after editing validation.cpp: {objects}")
        if scenario == "validation.h" and len(objects) < 2:
            raise RuntimeError("The header edit did not rebuild dependent objects")
        if not {"bin/bitcoind", "bin/test_bitcoin"} <= steps.keys():
            raise RuntimeError(f"Missing node or test link in {scenario}")

    total = 0
    for target in TARGETS:
        output = f"bin/{target}"
        if output not in steps:
            if process.returncode:
                continue
            if scenario == "clean":
                raise RuntimeError(f"Missing {output} in the clean build")
        ready, final = steps.get(output, ("", ""))
        size = (build / output).stat().st_size
        peak = rss[target] if output in steps else ""
        write([scenario, target, ready, final, peak, size, ""])
        total += size
    process.check_returncode()
    elapsed, peak = timing.read_text().split()
    write([scenario, "all", elapsed, "", peak, total, len(objects)])
    print(f"{scenario}: {elapsed} s, {peak} KiB peak RSS, {len(objects)} objects")


def run_compiler(compiler, opt, write):
    with TemporaryDirectory(dir=Path.cwd()) as temp:
        build = Path(temp) / "build"
        subprocess.run(["bash", Path(__file__).with_name("ftlc-build.bash"), build, JOBS,
                        compiler, f"-{opt}", "benchmark"], check=True)
        build_once(build, "clean", write)
        for scenario in SCENARIOS[1:]:
            source = Path("src/src") / scenario
            stat = source.stat()
            original = source.read_bytes()
            try:
                source.write_bytes(original + b"\n")
                build_once(build, scenario, write)
            finally:
                source.write_bytes(original)
                os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))


def rotate(items, shift):
    shift %= len(items)
    return items[shift:] + items[:shift]


def measure(opt, trial, runner):
    order = rotate(list(COMPILERS), trial - 1 - FLAGS.index(opt))
    failed = False
    with (RESULTS / f"{opt}-{trial}.csv").open("w", newline="", buffering=1) as stream:
        writer = csv.writer(stream)
        writer.writerow(["flag", "trial", "compiler", "version", "runner", "cpu", "vcpus", "ram_gib", "os",
                         "scenario", "target", "seconds", "final_seconds", "rss_kib", "bytes", "objects"])
        for compiler in order:
            print(f"::group::{compiler} -{opt}, trial {trial}")
            try:
                version = subprocess.check_output([COMPILERS[compiler], "--version"], text=True).splitlines()[0]
                print(version)

                def write(row):
                    writer.writerow([f"-{opt}", trial, compiler, version, *runner, *row])

                run_compiler(compiler, opt, write)
            except (OSError, subprocess.CalledProcessError, RuntimeError, KeyError, ValueError) as error:
                failed = True
                print(f"::error::{compiler} -{opt}: {error}")
            finally:
                print("::endgroup::")
    return failed


def run_batch(opt, trial):
    RESULTS.mkdir(exist_ok=True)
    cpu = next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
               if line.startswith("model name"))
    ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1024**3
    runner = (1 if trial == "all" else int(trial), cpu, len(os.sched_getaffinity(0)),
              f"{ram:.2f}", platform.freedesktop_os_release()["PRETTY_NAME"])
    trials = range(1, TRIALS + 1) if trial == "all" else [int(trial)]
    failed = False
    for number in trials:
        flags = rotate(FLAGS, 2 * (number - 1)) if opt == "all" else [opt]
        for flag in flags:
            if measure(flag, number, runner):
                failed = True
    return int(failed)


def report():
    rows = defaultdict(dict)
    runners = defaultdict(set)
    versions = set()
    for path in sorted(RESULTS.glob("*.csv")):
        with path.open(newline="") as stream:
            for row in csv.DictReader(stream):
                versions.add(row["version"])
                runner = tuple(row[key] for key in ("runner", "cpu", "vcpus", "ram_gib", "os"))
                trial = row["trial"]
                runners[runner].add(trial)
                samples = rows[row["target"], row["flag"], row["compiler"], row["scenario"]]
                if trial in samples:
                    raise ValueError(f"Duplicate measurement in {path}")
                samples[trial] = row
    if not rows:
        raise RuntimeError("No benchmark results")

    print("## Bitcoin Core build benchmark")
    print("\n" + " / ".join(sorted(versions)))
    print("\nPatched `97d3e0c9f7b8`, Ninja `-j3`, compiler caches disabled.")
    print("Single trial." if TRIALS == 1 else "Medians of three trials.")
    print("Each trial runs all selected flags and compilers sequentially on one runner. SQLite and CMake setup are excluded.")
    print("FTLC 0.5.2 treats `-O1` and `-O2` as `-O3`.")
    print("\n### Runners\n")
    print("| Runner | Trials | CPU | vCPUs | RAM (GiB) | OS |")
    print("|---|---|---|---:|---:|---|")
    for (number, *specs), trials in sorted(runners.items()):
        print("| " + " | ".join([number, ", ".join(sorted(trials)), *specs]) + " |")

    def metric(samples, field, scale=1):
        if len(samples) != TRIALS:
            return f"{len(samples)}/{TRIALS}"
        values = [float(s[field]) for s in samples.values() if s[field]]
        if not values:
            return "-"
        if len(values) != TRIALS:
            return "mixed"
        return f"{median(values) / scale:.2f}"

    flags = sorted({key[1] for key in rows})
    print("\n### Relative build times for all seven executables\n")
    print("Ratios use times from the same trial and runner. Values above 1x favor FTLC.")
    print("Incomplete samples show the number of available observations.\n")
    print("| Flag | Comparison | Clean | validation.cpp | validation.h |")
    print("|---|---|---:|---:|---:|")
    for flag in flags:
        for compiler in ("gcc", "clang"):
            cells = [f"`{flag}`", f"{compiler} / ftlc"]
            for scenario in SCENARIOS:
                other = rows["all", flag, compiler, scenario]
                ftlc = rows["all", flag, "ftlc", scenario]
                ratios = [float(other[t]["seconds"]) / float(ftlc[t]["seconds"])
                          for t in other.keys() & ftlc.keys()
                          if other[t]["runner"] == ftlc[t]["runner"] and float(ftlc[t]["seconds"]) > 0]
                cells.append(f"{median(ratios):.2f}x" if len(ratios) == TRIALS else f"{len(ratios)}/{TRIALS}")
            print("| " + " | ".join(cells) + " |")

    print("\nTimes are in seconds. Each executable shows **time from Ninja start to completion / final command duration**.")
    print("The seven targets share dependencies and build in parallel. Total time is measured independently.")
    print("Clean peak RSS is per process for the full build and for each executable's final command.")
    print("A dash means no rebuild.")
    for target in ["all", *TARGETS]:
        print(f"\n### {target if target != 'all' else 'All seven executables'}\n")
        print("| Flag | Compiler | Clean | validation.cpp | validation.h | Clean RSS (MiB) | Size (MiB) |")
        print("|---|---|---:|---:|---:|---:|---:|")
        for flag in flags:
            for compiler in ("ftlc", "gcc", "clang"):
                cells = [f"`{flag}`", compiler]
                for scenario in SCENARIOS:
                    samples = rows[target, flag, compiler, scenario]
                    elapsed = metric(samples, "seconds")
                    if target != "all" and len(samples) == TRIALS and elapsed not in ("-", "mixed"):
                        elapsed += " / " + metric(samples, "final_seconds")
                    cells.append(elapsed)
                clean = rows[target, flag, compiler, "clean"]
                cells.extend([metric(clean, "rss_kib", 1024), metric(clean, "bytes", 1024**2)])
                print("| " + " | ".join(cells) + " |")


if __name__ == "__main__":
    if sys.argv[1] == "report":
        report()
    else:
        sys.exit(run_batch(sys.argv[2], sys.argv[3]))
