#!/usr/bin/env bash
# Build a portable, CPU-only llama-server for one Aetherion runtime target.
#
# Usage: build-llama-cpp.sh <target> <llama.cpp source dir> <output dir>
#   target: linux-x64 | linux-arm64 | android-arm64
#
# The script never downloads model weights and never starts a server. It writes
#   <output>/aetherion-runtime-<target>/bin/llama-server
#   <output>/aetherion-runtime-<target>/BUILD-INFO.json
#   <output>/aetherion-runtime-<target>.tar.gz (+ .sha256)
# android-arm64 requires ANDROID_NDK (or ANDROID_NDK_HOME / ANDROID_NDK_LATEST_HOME).
set -Eeuo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

target="${1:?target required: linux-x64 | linux-arm64 | android-arm64}"
src="$(cd "${2:?llama.cpp source dir required}" && pwd)"
out="$(mkdir -p "${3:?output dir required}" && cd "$3" && pwd)"
jobs="${AIFT_BUILD_JOBS:-$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2)}"
build="$out/build-$target"
stage="$out/aetherion-runtime-$target"

common=(
  -G Ninja
  -DCMAKE_BUILD_TYPE=Release
  -DBUILD_SHARED_LIBS=OFF
  -DGGML_NATIVE=OFF
  -DLLAMA_BUILD_TESTS=OFF
  -DLLAMA_BUILD_EXAMPLES=OFF
  -DLLAMA_BUILD_TOOLS=ON
  -DLLAMA_BUILD_SERVER=ON
  -DLLAMA_BUILD_UI=OFF
  -DLLAMA_USE_PREBUILT_UI=OFF
  -DLLAMA_CONNECT=OFF
  -DLLAMA_OPENSSL=OFF
)

case "$target" in
  linux-x64|linux-arm64)
    host="$(uname -m)"
    if [[ "$target" == linux-x64 && "$host" != x86_64 ]] ||
       [[ "$target" == linux-arm64 && "$host" != aarch64 ]]; then
      echo "Refusing to label a $host build as $target; build on a matching runner." >&2
      exit 2
    fi
    extra=()
    ;;
  android-arm64)
    ndk="${ANDROID_NDK:-${ANDROID_NDK_LATEST_HOME:-${ANDROID_NDK_HOME:-}}}"
    if [[ -z "$ndk" || ! -f "$ndk/build/cmake/android.toolchain.cmake" ]]; then
      echo "Android NDK not found (set ANDROID_NDK)." >&2
      exit 2
    fi
    extra=(
      "-DCMAKE_TOOLCHAIN_FILE=$ndk/build/cmake/android.toolchain.cmake"
      -DANDROID_ABI=arm64-v8a
      -DANDROID_PLATFORM=android-28
      # Android 15+ devices may use 16 KiB pages: align every ELF LOAD segment to 16 KiB.
      # NDK r27+ honours ANDROID_SUPPORT_FLEXIBLE_PAGE_SIZES; older NDKs pass -z max-page-size=4096
      # themselves, so the explicit flag is also given through LDFLAGS, which CMake appends after
      # the toolchain's own linker flags (a later -z max-page-size wins).
      -DANDROID_SUPPORT_FLEXIBLE_PAGE_SIZES=ON
      -DGGML_OPENMP=OFF
      -DGGML_LLAMAFILE=OFF
    )
    export LDFLAGS="${LDFLAGS:+$LDFLAGS }-Wl,-z,max-page-size=16384"
    ;;
  *)
    echo "Unknown target: $target" >&2
    exit 2
    ;;
esac

cmake -S "$src" -B "$build" "${common[@]}" "${extra[@]}"
cmake --build "$build" --target llama-server -j "$jobs"

rm -rf "$stage"
mkdir -p "$stage/bin"
cp "$build/bin/llama-server" "$stage/bin/llama-server"
elf_check=""
if [[ "$target" == android-arm64 ]]; then
  # Gate: refuse to package an Android runtime that Android cannot run (unchanged checker).
  elf_check="$(python3 "$here/../android/aetherion-app/check-native-elf.py" "$stage/bin/llama-server")"
  load_align="$(readelf -lW "$stage/bin/llama-server" | awk '$1=="LOAD"{print $NF}' | sort -u | tr '\n' ' ')"
  echo "android-arm64 llama-server: NEEDED [$elf_check], LOAD alignment $load_align"
fi
cp "$src/LICENSE" "$stage/LICENSE.llama.cpp"
python3 "$here/third-party-notices.py" "$src" "$stage/THIRD-PARTY-NOTICES.txt"

src_commit="$(git -C "$src" rev-parse HEAD 2>/dev/null || echo unknown)"
src_tag="$(git -C "$src" describe --tags --exact-match 2>/dev/null || echo "")"
python3 - "$stage/BUILD-INFO.json" "$target" "$src_commit" "$src_tag" "${load_align:-}" "${LDFLAGS:-}" <<'PY'
import json, platform, sys, datetime
path, target, commit, tag, align, ldflags = sys.argv[1:7]
json.dump({
    "schema": "aift.aetherion.runtime-build.v1",
    "target": target,
    "component": "llama-server",
    "upstream": "https://github.com/ggml-org/llama.cpp",
    "upstream_commit": commit,
    "upstream_tag": tag or None,
    "upstream_license": "MIT",
    "backend": "cpu",
    "build_host": platform.machine(),
    "linker_flags": ldflags or None,
    "elf_load_alignment": align.split() or None,
    "built_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
}, open(path, "w"), indent=2)
PY

tar -C "$out" -czf "$out/aetherion-runtime-$target.tar.gz" "aetherion-runtime-$target"
(cd "$out" && sha256sum "aetherion-runtime-$target.tar.gz" > "aetherion-runtime-$target.tar.gz.sha256")
cat "$out/aetherion-runtime-$target.tar.gz.sha256"
