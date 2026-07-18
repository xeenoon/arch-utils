#!/usr/bin/env bash
# Cross-compile the triangle renderer for iOS from Linux and prove the
# toolchain end to end:
#   1. triangle.c (the exact same file the Linux build uses) -> arm64
#      Mach-O object against OpenGLES.framework headers from the iOS SDK
#   2. hello-ios.c -> a fully *linked* arm64-apple-ios Mach-O executable
#      (ld64.lld resolving printf against the SDK's libSystem.tbd stubs)
# Then verifies both with llvm-objdump/llvm-otool.
#
# Prereqs: examples/ios-triangle/setup-ios-toolchain.sh
set -euo pipefail
cd "$(dirname "$0")"

DEST="${IOS_TOOLCHAIN_DIR:-$HOME/ios-toolchain}"
SDK_NAME="${IOS_SDK_NAME:-iPhoneOS16.5.sdk}"
SDK="$DEST/sdks/$SDK_NAME"
TARGET=arm64-apple-ios15.0

[ -d "$SDK" ] || { echo "SDK missing — run setup-ios-toolchain.sh first"; exit 1; }

echo "== 1. shared renderer -> iOS object file =="
clang -target $TARGET -isysroot "$SDK" -DGLES_SILENCE_DEPRECATION \
    -O2 -Wall -c triangle.c -o triangle-ios.o
llvm-objdump --macho --private-header triangle-ios.o

echo
echo "== 2. linked iOS executable =="
cat > /tmp/hello-ios.c <<'EOF'
#include <stdio.h>
int main(void) { printf("hello from a Mach-O built on Linux\n"); return 0; }
EOF
clang -target $TARGET -isysroot "$SDK" -fuse-ld=lld /tmp/hello-ios.c -o hello-ios
llvm-objdump --macho --private-header hello-ios
echo
echo "-- dynamic libraries --"
llvm-objdump --macho --dylibs-used hello-ios

echo
echo "iOS cross-build: PASS (arm64-apple-ios object + linked executable)"
