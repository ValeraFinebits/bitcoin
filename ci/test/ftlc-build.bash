#!/usr/bin/env bash
set -euo pipefail

build=$1
jobs=$2
compiler=${3:-ftlc}
opt=${4:--O0}
mode=${5:-build}
export LC_ALL=C TZ=UTC FTLC_NOCACHE=1 FTLC_JOBS=1
link_flags=$opt
includes=
extra=()
case "$compiler" in
  ftlc)
    export CC="$PWD/ftlc" CXX="$PWD/ftlc" PATH="$PWD:$PATH"
    includes=$FTLC_INCLUDES
    link_flags+=" -j $jobs"
    if [[ $mode == benchmark ]]; then
      export CFLAGS=--cache=off CXXFLAGS=--cache=off
    fi
    ;;
  gcc) export CC=gcc-15 CXX=g++-15 ;;
  clang)
    export CC=clang-21 CXX=clang++-21
    CFLAGS="--gcc-install-dir=$(dirname "$(g++-15 -print-file-name=libgcc.a)")"
    export CFLAGS CXXFLAGS="$CFLAGS"
    ;;
  *) exit 2 ;;
esac
c_opt=$opt
if [[ $mode == benchmark ]]; then
  extra+=("-DCMAKE_CXX_LINKER_LAUNCHER=/usr/bin/time;-a;-o;$build/link-rss;-f;%M %C"
          "-DCMAKE_C_FLAGS=${CFLAGS:-} $opt")
  c_opt=
fi
mkdir "$build"
"$CC" ${CFLAGS:+"$CFLAGS"} "$opt" -DSQLITE_DQS=0 -DSQLITE_DEFAULT_MEMSTATUS=0 -DSQLITE_OMIT_DEPRECATED \
  -DSQLITE_OMIT_SHARED_CACHE -DSQLITE_OMIT_JSON -DSQLITE_LIKE_DOESNT_MATCH_BLOBS \
  -DSQLITE_OMIT_DECLTYPE -DSQLITE_OMIT_PROGRESS_CALLBACK -DSQLITE_OMIT_AUTOINIT \
  -DSQLITE_OMIT_LOAD_EXTENSION -DSQLITE_THREADSAFE=1 -c sqlite/sqlite3.c -o "$build/sqlite3.o"
ar rcs "$build/libsqlite3.a" "$build/sqlite3.o"
cmake -S src -B "$build" -G Ninja \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_FLAGS_RELEASE="$opt" -DCMAKE_C_FLAGS_RELEASE="$c_opt" \
  -DCMAKE_C_FLAGS_RELWITHDEBINFO="$c_opt" "-DCMAKE_EXE_LINKER_FLAGS_RELEASE=$link_flags" \
  "-DAPPEND_CPPFLAGS=$includes -DBOOST_NO_AUTO_PTR -U_FORTIFY_SOURCE -w" \
  -DSQLite3_LIBRARY="$build/libsqlite3.a" -DSQLite3_INCLUDE_DIR="$PWD/sqlite" \
  -DWITH_CCACHE=OFF -DENABLE_IPC=OFF -DSECP256K1_ASM=OFF \
  -DHAVE_SSE41=OFF -DHAVE_AVX2=OFF -DHAVE_CLMUL=OFF \
  -DCMAKE_JOB_POOLS=link_pool=1 -DCMAKE_JOB_POOL_LINK=link_pool "${extra[@]}"
if [[ $mode == benchmark ]]; then
  exit 0
fi
read -ra programs <<< "$TARGETS"
ninja -C "$build" -j "$jobs" "${programs[@]}"
