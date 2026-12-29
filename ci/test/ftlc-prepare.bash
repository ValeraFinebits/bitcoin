#!/usr/bin/env bash
set -euo pipefail

version=$1
checksum=$2
revision=97d3e0c9f7b8ed07bfdcd0280d091edc077fec8c
work="$RUNNER_TEMP/ftlc"
patch="$GITHUB_WORKSPACE/ci/test/ftlc.patch"
export LC_ALL=C
SOURCE_DATE_EPOCH=$(git show -s --format=%ct "$revision")
echo "SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH" >> "$GITHUB_ENV"
mkdir -p "$work"/{src,sqlite,headers}
git archive "$revision" | tar -xf - -C "$work/src"
cd "$work"
(cd /usr/include && sed -n 's|^--- a/src/boost/|boost/|p' "$patch" | xargs cp --parents -t "$work/src/src")
git -C src apply --unidiff-zero "$patch"

curl -q -fsSL --retry 3 --proto '=https' "https://rysana.com/ftlc/releases/$version/ftlc-x64-linux" -o ftlc
curl -q -fsSL --retry 3 --proto '=https' https://sqlite.org/2025/sqlite-autoconf-3500400.tar.gz -o sqlite.tar.gz
echo "$checksum  ftlc" | sha256sum -c
echo 'a3db587a1b92ee5ddac2f66b3edb41b26f9c867275782d46c3a088977d6a5b18  sqlite.tar.gz' | sha256sum -c
tar -xzf sqlite.tar.gz -C sqlite --strip-components=1 sqlite-autoconf-3500400/sqlite3.{c,h}
find src sqlite -type f -print0 | sort -z | xargs -0 sha256sum > sources.sha256
echo '811d8146d5f11d8a0b0fae6945c48c533cf5adaef4d39e742a701321994a68b9  sources.sha256' | sha256sum -c
chmod +x ftlc
