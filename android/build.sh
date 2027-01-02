#!/bin/sh
# Builds the Android app without Gradle: aapt2, javac, d8 (or dx), zipalign, apksigner.
#   ANDROID_HOME   an Android SDK with a platform (36 or newer) and build-tools; or
#   ANDROID_JAR    android.jar of the platform, with the tools found through PATH
#   RES_JAR        another android.jar for aapt2, when an old aapt2 cannot read the resources of the newest one
#   KEYSTORE, KEYSTORE_PASS   what it is signed with; without them the result is unsigned
# The app is written in Java 8 without lambdas, so that the old dx of Debian can compile it too.
set -eu
cd "$(dirname "$0")"
out=${OUT:-build}
version=$(cat version)
code=$(echo "$version" | awk -F. '{print $1 * 10000 + $2 * 100 + $3}')
if [ -n "${ANDROID_HOME:-}" ]; then
  tools=$(find "$ANDROID_HOME/build-tools" -maxdepth 1 -name '[0-9]*' ! -name '*rc*' | sort -V | tail -n 1)
  PATH="$tools:$PATH"
  ANDROID_JAR=${ANDROID_JAR:-$(find "$ANDROID_HOME/platforms" -maxdepth 2 -name android.jar | sort -V | tail -n 1)}
fi
# Play Protect warns of apps made for an Android more than two versions older than the phone's: raise the target every year.
# 37 needs one thing more, the permission ACCESS_LOCAL_NETWORK, asked for before the address at home is used.
[ -f "${ANDROID_JAR:-}" ] || { echo "android.jar not found: set ANDROID_HOME or ANDROID_JAR" >&2; exit 1; }
mkdir -p "$out/classes" "$out/gen"

aapt2 compile --dir res -o "$out/res.zip"
aapt2 link -I "${RES_JAR:-$ANDROID_JAR}" --manifest AndroidManifest.xml --java "$out/gen" --min-sdk-version 26 --target-sdk-version 36 --compile-sdk-version-code 36 --compile-sdk-version-name 16 \
  --version-code "$code" --version-name "$version" -o "$out/base.apk" "$out/res.zip"
find src "$out/gen" -name '*.java' > "$out/sources"
javac -encoding UTF-8 -source 8 -target 8 -bootclasspath "$ANDROID_JAR" -Xlint:all,-options,-serial,-deprecation -d "$out/classes" @"$out/sources"
if command -v d8 >/dev/null 2>&1; then
  find "$out/classes" -name '*.class' > "$out/classlist"
  d8 --release --min-api 26 --lib "$ANDROID_JAR" --output "$out" @"$out/classlist"
else
  dalvik-exchange --dex --min-sdk-version=26 --output="$out/classes.dex" "$out/classes"
fi
cp "$out/base.apk" "$out/full.apk"
python3 - "$out" <<'P'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1] + "/full.apk", "a", zipfile.ZIP_DEFLATED) as z:
    z.write(sys.argv[1] + "/classes.dex", "classes.dex")
P
zipalign -f 4 "$out/full.apk" "$out/aligned.apk"
if [ -n "${KEYSTORE:-}" ]; then
  apksigner sign --ks "$KEYSTORE" --ks-pass env:KEYSTORE_PASS --v1-signing-enabled false --out "$out/qBot-$version.apk" "$out/aligned.apk"
  apksigner verify --verbose --min-sdk-version 26 "$out/qBot-$version.apk"
else
  cp "$out/aligned.apk" "$out/qBot-$version-unsigned.apk"
fi
ls -l "$out"/qBot-*.apk
