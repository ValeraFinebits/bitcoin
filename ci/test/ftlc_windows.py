#!/usr/bin/env python3
"""Native Windows setup and process measurements for ftlc-benchmark.py."""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

MSVC_FLAGS = {"O0": "/Od", "O2": "/O2", "Os": "/O1"}


def run_timed(command):
    import win32event
    import win32job
    import win32process

    job = win32job.CreateJobObject(None, "")
    start = time.perf_counter()
    process, thread, _, _ = win32process.CreateProcess(
        None, subprocess.list2cmdline(command), None, None, True, win32process.CREATE_SUSPENDED,
        None, None, win32process.STARTUPINFO(),
    )
    try:
        win32job.AssignProcessToJobObject(job, process)
        win32process.ResumeThread(thread)
        win32event.WaitForSingleObject(process, win32event.INFINITE)
    except BaseException:
        win32process.TerminateProcess(process, 1)
        raise
    elapsed = time.perf_counter() - start
    info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    return win32process.GetExitCodeProcess(process), f"{elapsed:.2f}", info["PeakProcessMemoryUsed"] // 1024


def runner_info():
    import win32api
    import win32con

    key = win32api.RegOpenKey(win32con.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
    cpu = win32api.RegQueryValueEx(key, "ProcessorNameString")[0].strip()
    return cpu, os.cpu_count(), win32api.GlobalMemoryStatusEx()["TotalPhys"] / 1024**3


def msvc_deps_prefix(build):
    header = build / "probe.h"
    header.touch()
    probe = build / "probe.cpp"
    probe.write_text(f'#include "{header}"\n', encoding="utf-8")
    output = subprocess.check_output(["cl", "/nologo", "/showIncludes", "/Zs", probe], stderr=subprocess.STDOUT)
    prefix, found, _ = output.splitlines()[-1].partition(bytes(header))
    if not found or not prefix:
        raise RuntimeError(f"Cannot identify the MSVC /showIncludes prefix: {output!r}")
    script = build / "includes.cmake"
    script.write_bytes(b"cmake_language(DEFER CALL set CMAKE_CL_SHOWINCLUDES_PREFIX [=[" + prefix + b"]=])\n")
    return script


def configure(build, jobs, compiler, opt):
    root = Path.cwd()
    build.mkdir()
    sqlite = root / "sqlite"
    defines = [f"-DSQLITE_{name}" for name in (
        "DQS=0", "DEFAULT_MEMSTATUS=0", "OMIT_DEPRECATED", "OMIT_SHARED_CACHE", "OMIT_JSON",
        "LIKE_DOESNT_MATCH_BLOBS", "OMIT_DECLTYPE", "OMIT_PROGRESS_CALLBACK", "OMIT_AUTOINIT",
        "OMIT_LOAD_EXTENSION", "THREADSAFE=1",
    )]
    if compiler == "ftlc":
        cc = (root / "ftlc.exe").as_posix()
        flag = f"-{opt}"
        obj, lib = build / "sqlite3.o", build / "libsqlite3.a"
        subprocess.run([cc, "--cache=off", flag, *defines, "-c", (sqlite / "sqlite3.c").as_posix(),
                        "-o", obj.as_posix()], check=True)
        subprocess.run(["llvm-ar", "rcs", lib, obj], check=True)
        rules = build / "ftlc.cmake"
        rules.write_text('set(CMAKE_EXECUTABLE_SUFFIX ".exe")\n', encoding="ascii")
        extra = [
            "-DCMAKE_SYSTEM_NAME=Linux", "-DCMAKE_SYSTEM_PROCESSOR=x86_64", "-DCMAKE_SKIP_RPATH=ON",
            f"-DCMAKE_USER_MAKE_RULES_OVERRIDE={rules.as_posix()}",
            f"-DCMAKE_AR={Path(shutil.which('llvm-ar')).as_posix()}",
            f"-DCMAKE_RANLIB={Path(shutil.which('llvm-ranlib')).as_posix()}",
            "-DCMAKE_C_FLAGS=--cache=off", "-DCMAKE_CXX_FLAGS=--cache=off",
            f"-DCMAKE_EXE_LINKER_FLAGS_RELEASE={flag} -j {jobs}",
            "-DAPPEND_CPPFLAGS=-DBOOST_NO_AUTO_PTR -U_FORTIFY_SOURCE -w",
        ]
    else:
        cc, flag = "cl", MSVC_FLAGS[opt]
        obj, lib = build / "sqlite3.obj", build / "sqlite3.lib"
        subprocess.run([cc, "/nologo", "/MD", flag, *defines, "/c", sqlite / "sqlite3.c", f"/Fo{obj}"], check=True)
        subprocess.run(["lib", "/nologo", f"/OUT:{lib}", obj], check=True)
        extra = [
            f"-DCMAKE_PROJECT_INCLUDE={msvc_deps_prefix(build).as_posix()}",
            "-DCXX_SUPPORTS__FNO_EXTENDED_IDENTIFIERS=OFF", "-DCXX_SUPPORTS__FMACRO_PREFIX_MAP_A_B=OFF",
            "-DCXX_SUPPORTS__FSTACK_REUSE_NONE=OFF", "-DLINKER_SUPPORTS__FSTACK_REUSE_NONE=OFF",
            "-DAPPEND_CPPFLAGS=/DBOOST_NO_AUTO_PTR /w /utf-8 /bigobj /Zc:__cplusplus /Zc:preprocessor",
            "-DCMAKE_EXE_LINKER_FLAGS_RELEASE=/INCREMENTAL:NO",
        ]

    launcher = f"{Path(sys.executable).as_posix()};{Path(__file__).as_posix()};$<TARGET_PROPERTY:NAME>"
    subprocess.run([
        "cmake", "-S", "src", "-B", build, "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
        f"-DCMAKE_C_COMPILER={cc}", f"-DCMAKE_CXX_COMPILER={cc}", f"-DCMAKE_CXX_LINKER_LAUNCHER={launcher}",
        f"-DCMAKE_CXX_FLAGS_RELEASE={flag}", f"-DCMAKE_C_FLAGS_RELEASE={flag}",
        f"-DCMAKE_C_FLAGS_RELWITHDEBINFO={flag}",
        f"-DBoost_DIR={root.as_posix()}/lib/x86_64-linux-gnu/cmake/Boost-1.90.0",
        f"-DSQLite3_LIBRARY={lib.as_posix()}", f"-DSQLite3_INCLUDE_DIR={sqlite.as_posix()}",
        "-DWITH_CCACHE=OFF", "-DENABLE_IPC=OFF", "-DSECP256K1_ASM=OFF",
        "-DHAVE_SSE41=OFF", "-DHAVE_AVX2=OFF", "-DHAVE_CLMUL=OFF",
        "-DCMAKE_JOB_POOLS=link_pool=1", "-DCMAKE_JOB_POOL_LINK=link_pool", *extra,
    ], check=True)


if __name__ == "__main__":
    code, _, peak = run_timed(sys.argv[2:])
    if code == 0:
        with Path("link-memory").open("a", encoding="ascii") as stream:
            print(sys.argv[1], peak, file=stream)
    sys.exit(code)
