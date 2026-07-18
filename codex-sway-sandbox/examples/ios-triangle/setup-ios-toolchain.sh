#!/usr/bin/env bash
# Fetch an iOS SDK usable for cross-compiling from Linux.
#
# Uses the community-repacked SDKs from github.com/theos/sdks (sparse clone,
# only the one SDK dir). Note: Apple's EULA does not permit redistributing
# the SDK, so this is the "cursed but standard" route the jailbreak/theos
# community has used for years; the clean alternative is extracting it from
# an Xcode .xip you download with your own Apple ID (xar + pbzx).
#
# The compiler and linker are stock Arch packages: clang (any recent) and
# lld (provides ld64.lld, LLVM's Mach-O linker) — install with:
#   sudo pacman -S --needed clang lld
#
# SDK lands outside the repo (default ~/ios-toolchain); never commit it.
set -euo pipefail

DEST="${IOS_TOOLCHAIN_DIR:-$HOME/ios-toolchain}"
SDK_NAME="${IOS_SDK_NAME:-iPhoneOS16.5.sdk}"

if [ -d "$DEST/sdks/$SDK_NAME" ]; then
    echo "already present: $DEST/sdks/$SDK_NAME"
    exit 0
fi

mkdir -p "$DEST"
if [ ! -d "$DEST/sdks/.git" ]; then
    git clone --depth 1 --filter=blob:none --sparse \
        https://github.com/theos/sdks "$DEST/sdks"
fi
git -C "$DEST/sdks" sparse-checkout set "$SDK_NAME"

echo "SDK ready: $DEST/sdks/$SDK_NAME"
