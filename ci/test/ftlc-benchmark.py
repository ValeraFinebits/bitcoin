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

WINDOWS = os.name == "nt"
if WINDOWS:
    import ftlc_windows

    COMPILERS = {"ftlc": "./ftlc.exe", "msvc": "cl"}
    FLAGS = tuple(ftlc_windows.MSVC_FLAGS)
    MEMORY_FIELD, MEMORY_LABEL = "commit_kib", "commit"
else:
    COMPILERS = {"ftlc": "./ftlc", "clang": "clang++-21", "gcc": "g++-15"}
    FLAGS = ("O0", "O1", "O2", "O3", "Os")
    MEMORY_FIELD, MEMORY_LABEL = "rss_kib", "RSS"

TARGETS = os.environ["TARGETS"].split()
OUTPUTS = {target: f"bin/{target}" + (".exe" if WINDOWS else "") for target in TARGETS}
TRIALS = int(os.environ.get("TRIALS", "3"))
SCENARIOS = ("clean", "clientversion.cpp", "clientversion.h")
RESULTS = Path("results")
JOBS = "3"


def build_once(build, scenario, write):
    log = build / ".ninja_log"
    offset = log.stat().st_size if log.exists() else 0
    link_log = build / ("link-memory" if WINDOWS else "link-rss")
    link_log.write_text("")
    command = ["ninja", "-C", build, "-j", JOBS, "-k", "0", *TARGETS]
    if WINDOWS:
        code, elapsed, peak = ftlc_windows.run_timed(command)
    else:
        timing = build / "time"
        code = subprocess.run(["/usr/bin/time", "-o", timing, "-f", "%e %M", *command]).returncode
        if not code:
            elapsed, peak = timing.read_text().split()
    with log.open() as stream:
        stream.seek(offset)
        steps = {}
        for line in stream:
            if not line.startswith("#"):
                start, end, _, output, _ = line.rstrip().split("\t")
                steps[output.replace("\\", "/")] = (int(end) / 1000, (int(end) - int(start)) / 1000)
    memory = {}
    for line in link_log.read_text().splitlines():
        if WINDOWS:
            target, kib = line.split()
            memory[target] = int(kib)
        else:
            match = re.search(r"^(\d+) .* -o bin/(\S+)", line)
            if match:
                memory[match[2]] = int(match[1])

    objects = [name for name in steps if name.endswith((".o", ".obj"))]
    if not code:
        if scenario.endswith(".cpp") and (len(objects) != 1 or Path(objects[0]).stem != scenario):
            raise RuntimeError(f"Unexpected objects after editing {scenario}: {objects}")
        if scenario.endswith(".h") and len(objects) < 2:
            raise RuntimeError("The header edit did not rebuild dependent objects")
        missing = [target for target, output in OUTPUTS.items() if output not in steps or target not in memory]
        if missing:
            raise RuntimeError(f"Missing link records in {scenario}: {', '.join(missing)}")

    total = 0
    for target, output in OUTPUTS.items():
        if output not in steps or target not in memory:
            continue
        ready, final = steps[output]
        size = (build / output).stat().st_size
        write([scenario, target, ready, final, memory[target], size, ""])
        total += size
    if code:
        raise subprocess.CalledProcessError(code, command)
    write([scenario, "all", elapsed, "", peak, total, len(objects)])
    print(f"{scenario}: {elapsed} s, {peak} KiB peak {MEMORY_LABEL}, {len(objects)} objects")


def run_compiler(compiler, opt, write):
    with TemporaryDirectory(dir=Path.cwd()) as temp:
        build = Path(temp) / "build"
        if WINDOWS:
            ftlc_windows.configure(build, JOBS, compiler, opt)
        else:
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


def compiler_flag(compiler, opt):
    return ftlc_windows.MSVC_FLAGS[opt] if compiler == "msvc" else f"-{opt}"


def measure(opt, trial, runner):
    order = rotate(list(COMPILERS), trial - 1 - FLAGS.index(opt))
    failed = False
    with (RESULTS / f"{opt}-{trial}.csv").open("w", newline="", buffering=1) as stream:
        writer = csv.writer(stream)
        writer.writerow(["flag", "trial", "compiler", "version", "runner", "cpu", "vcpus", "ram_gib", "os",
                         "scenario", "target", "seconds", "final_seconds", MEMORY_FIELD, "bytes", "objects"])
        for compiler in order:
            flag = compiler_flag(compiler, opt)
            print(f"::group::{compiler} {flag}, trial {trial}")
            try:
                if compiler == "msvc":
                    version = subprocess.check_output(["cl"], stderr=subprocess.STDOUT, text=True, errors="replace").splitlines()[0]
                else:
                    version = subprocess.check_output([COMPILERS[compiler], "--version"], text=True).splitlines()[0]
                print(version)

                def write(row):
                    writer.writerow([flag, trial, compiler, version, *runner, *row])

                run_compiler(compiler, opt, write)
            except (OSError, subprocess.CalledProcessError, RuntimeError, KeyError, ValueError) as error:
                failed = True
                print(f"::error::{compiler} {flag}: {error}")
            finally:
                print("::endgroup::")
    return failed


def run_batch(opt, trial):
    RESULTS.mkdir(exist_ok=True)
    if WINDOWS:
        cpu, cores, ram = ftlc_windows.runner_info()
        system = platform.platform()
    else:
        cpu = next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                   if line.startswith("model name"))
        ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1024**3
        cores = len(os.sched_getaffinity(0))
        system = platform.freedesktop_os_release()["PRETTY_NAME"]
    runner = (1 if trial == "all" else int(trial), cpu, cores, f"{ram:.2f}", system)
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
    modes = {compiler_flag(compiler, opt): opt for opt in FLAGS for compiler in COMPILERS}
    for path in sorted(RESULTS.glob("*.csv")):
        with path.open(newline="") as stream:
            for row in csv.DictReader(stream):
                versions.add(row["version"])
                runner = tuple(row[key] for key in ("runner", "cpu", "vcpus", "ram_gib", "os"))
                trial = row["trial"]
                runners[runner].add(trial)
                samples = rows[row["target"], modes[row["flag"]], row["compiler"], row["scenario"]]
                if trial in samples:
                    raise ValueError(f"Duplicate measurement in {path}")
                samples[trial] = row
    if not rows:
        raise RuntimeError("No benchmark results")

    print(f"## Bitcoin Core build benchmark ({'Windows' if WINDOWS else 'Linux'})")
    print("\n" + " / ".join(sorted(versions)))
    print("\nPatched `97d3e0c9f7b8`, Ninja `-j3`, compiler caches disabled.")
    print("Single trial." if TRIALS == 1 else "Medians of three trials.")
    print("Each trial runs all selected flags and compilers sequentially on one runner. SQLite and CMake setup are excluded.")
    if WINDOWS:
        print("FTLC uses its POSIX runtime and MSVC uses the Windows SDK. Both build native x64 executables.")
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

    options = sorted({key[1] for key in rows})
    print("\n### Relative build times for all seven executables\n")
    print("Ratios use times from the same trial and runner. Values above 1x favor FTLC.")
    print("Incomplete samples show the number of available observations.\n")
    columns = " | ".join(("Clean", *SCENARIOS[1:]))
    print(f"| Flag | Comparison | {columns} |")
    print("|---|---|---:|---:|---:|")
    comparisons = ("msvc",) if WINDOWS else ("gcc", "clang")
    for opt in options:
        for compiler in comparisons:
            label = f"`-{opt}`"
            if WINDOWS:
                label += f" / `{compiler_flag(compiler, opt)}`"
            cells = [label, f"{compiler} / ftlc"]
            for scenario in SCENARIOS:
                other = rows["all", opt, compiler, scenario]
                ftlc = rows["all", opt, "ftlc", scenario]
                ratios = [float(other[t]["seconds"]) / float(ftlc[t]["seconds"])
                          for t in other.keys() & ftlc.keys()
                          if other[t]["runner"] == ftlc[t]["runner"] and float(ftlc[t]["seconds"]) > 0]
                cells.append(f"{median(ratios):.2f}x" if len(ratios) == TRIALS else f"{len(ratios)}/{TRIALS}")
            print("| " + " | ".join(cells) + " |")

    print("\nTimes are in seconds. Each executable shows **time from Ninja start to completion / final command duration**.")
    print("The seven targets share dependencies and build in parallel. Total time is measured independently.")
    print(f"Clean peak {MEMORY_LABEL} is per process for the full build and for each executable's final command.")
    print("Both incremental builds must relink all seven executables.")
    for target in ["all", *TARGETS]:
        print(f"\n### {target if target != 'all' else 'All seven executables'}\n")
        print(f"| Flag | Compiler | {columns} | Clean {MEMORY_LABEL} (MiB) | Size (MiB) |")
        print("|---|---|---:|---:|---:|---:|---:|")
        for opt in options:
            for compiler in ("ftlc", *comparisons):
                cells = [f"`{compiler_flag(compiler, opt)}`", compiler]
                for scenario in SCENARIOS:
                    samples = rows[target, opt, compiler, scenario]
                    elapsed = metric(samples, "seconds")
                    if target != "all" and len(samples) == TRIALS and elapsed not in ("-", "mixed"):
                        elapsed += " / " + metric(samples, "final_seconds")
                    cells.append(elapsed)
                clean = rows[target, opt, compiler, "clean"]
                cells.extend([metric(clean, MEMORY_FIELD, 1024), metric(clean, "bytes", 1024**2)])
                print("| " + " | ".join(cells) + " |")


if __name__ == "__main__":
    if sys.argv[1] == "report":
        report()
    else:
        sys.exit(run_batch(sys.argv[2], sys.argv[3]))
