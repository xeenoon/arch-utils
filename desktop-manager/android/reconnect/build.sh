#!/usr/bin/env bash
# No Gradle daemon, dependency downloads or embedded signing credentials.
set -euo pipefail

src=$(cd "$(dirname "$0")" && pwd)
sdk=${ANDROID_HOME:-"$HOME/Android/Sdk"}
tools="$sdk/build-tools/${BUILD_TOOLS_VERSION:-36.0.0}"
platform="$sdk/platforms/android-36/android.jar"
out=${1:-"$src/build"}
mkdir -p "$out"
out=$(realpath "$out")
tmp=$(mktemp -d "$out/.compile-XXXXXXXX")
trap 'rm -r -- "$tmp"' EXIT
mkdir -p "$tmp"/{gen,classes,dex}
"$tools/aapt2" compile --dir "$src/res" -o "$tmp/res.zip"
"$tools/aapt2" link -I "$platform" --manifest "$src/AndroidManifest.xml" \
    --java "$tmp/gen" -o "$tmp/resources.apk" "$tmp/res.zip"
javac --release 17 -Xlint:all -Werror -cp "$platform" -d "$tmp/classes" \
    "$src"/src/*.java "$tmp/gen/io/github/archutils/reconnect/R.java"
jar --create --file "$tmp/app.jar" -C "$tmp/classes" .
"$tools/d8" --release --lib "$platform" --min-api 34 --output "$tmp/dex" "$tmp/app.jar"
zip -q -j "$tmp/resources.apk" "$tmp/dex/classes.dex"
"$tools/zipalign" -f 4 "$tmp/resources.apk" "$out/reconnect-unsigned.apk"
echo "Built $out/reconnect-unsigned.apk"
