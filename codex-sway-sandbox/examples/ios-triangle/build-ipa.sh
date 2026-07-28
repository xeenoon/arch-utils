#!/usr/bin/env bash
# Build a real, unsigned iPhone application bundle and package it as an IPA.
# A sideloader such as iLoader supplies the Apple certificate and provisioning
# profile, rewrites/signs the bundle, and installs it on a paired device.
set -euo pipefail
cd "$(dirname "$0")"

toolchain="${IOS_TOOLCHAIN_DIR:-$HOME/ios-toolchain}"
sdk_name="${IOS_SDK_NAME:-iPhoneOS16.5.sdk}"
sdk="$toolchain/sdks/$sdk_name"
target="${IOS_TARGET:-arm64-apple-ios15.0}"
bundle_id="${IOS_BUNDLE_ID:-dev.codex-sway-sandbox.ios-triangle}"
build_dir="${IOS_BUILD_DIR:-$PWD/build-ios}"
app_dir="$build_dir/Payload/Triangle.app"
ipa="$build_dir/triangle-unsigned.ipa"

if [[ ! "$bundle_id" =~ ^[A-Za-z0-9][A-Za-z0-9.-]+$ ]]; then
    echo "invalid IOS_BUNDLE_ID: $bundle_id" >&2
    exit 2
fi
[ -d "$sdk" ] || { echo "iOS SDK missing: $sdk" >&2; exit 1; }
command -v clang >/dev/null || { echo "clang is required" >&2; exit 1; }
command -v ld64.lld >/dev/null || { echo "ld64.lld is required" >&2; exit 1; }
command -v llvm-objdump >/dev/null || { echo "llvm-objdump is required" >&2; exit 1; }
command -v bsdtar >/dev/null || { echo "bsdtar is required" >&2; exit 1; }

case "$build_dir" in
    "$PWD"|/|"") echo "refusing unsafe IOS_BUILD_DIR: $build_dir" >&2; exit 2 ;;
esac
rm -rf -- "$build_dir"
mkdir -p "$app_dir"

common=(-target "$target" -isysroot "$sdk" -O2 -Wall -Wextra
        -DGLES_SILENCE_DEPRECATION)

clang "${common[@]}" -c triangle.c -o "$build_dir/triangle.o"
clang "${common[@]}" -fobjc-arc -c main_ios.m -o "$build_dir/main_ios.o"
clang -target "$target" -isysroot "$sdk" -fuse-ld=lld \
    "$build_dir/main_ios.o" "$build_dir/triangle.o" \
    -framework Foundation -framework UIKit -framework CoreGraphics \
    -framework QuartzCore \
    -framework OpenGLES -lobjc -Wl,-dead_strip \
    -o "$app_dir/Triangle"

sed "s|@BUNDLE_ID@|$bundle_id|g" Info.plist.in > "$app_dir/Info.plist"
chmod 755 "$app_dir/Triangle"

(
    cd "$build_dir"
    bsdtar --format zip -cf "$(basename "$ipa")" Payload
)

echo "== Mach-O =="
llvm-objdump --macho --private-header "$app_dir/Triangle" | \
    sed -n '1,18p'
echo
echo "== Linked frameworks =="
llvm-objdump --macho --dylibs-used "$app_dir/Triangle"
echo
echo "Unsigned IPA: $ipa"
echo "Bundle ID:    $bundle_id"
