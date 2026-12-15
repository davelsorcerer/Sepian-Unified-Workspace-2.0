#!/usr/bin/env bash
# Build TapeMeasure.apk with the Android SDK tools, without Gradle.
#
# Needs: an Android SDK (ANDROID_HOME, or ~/Android/Sdk) with build-tools and
# one platform, a JDK 17 (JAVA_HOME, or java on the PATH), and python3.
set -euo pipefail
cd "$(dirname "$0")"

SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Android/Sdk}}"
if [ ! -d "$SDK" ]; then
    echo "Android SDK not found. Set ANDROID_HOME." >&2
    exit 1
fi

BT="$(ls -d "$SDK"/build-tools/*/ 2>/dev/null | sort -V | tail -1)"
PLATFORM="$(ls -d "$SDK"/platforms/android-*/ 2>/dev/null | sort -V | tail -1)"
if [ -z "$BT" ] || [ -z "$PLATFORM" ]; then
    echo "The SDK needs build-tools and a platform." >&2
    exit 1
fi
BT="${BT%/}"
PLATFORM="${PLATFORM%/}"
ANDROID_JAR="$PLATFORM/android.jar"

JAVA="${JAVA_HOME:+$JAVA_HOME/bin/}java"
JAVAC="${JAVA_HOME:+$JAVA_HOME/bin/}javac"
KEYTOOL="${JAVA_HOME:+$JAVA_HOME/bin/}keytool"
if ! command -v "$JAVA" >/dev/null 2>&1; then
    echo "No java found. Set JAVA_HOME to a JDK 17." >&2
    exit 1
fi
# d8, apksigner and keytool call java by name, so put the JDK on the PATH.
if [ -n "${JAVA_HOME:-}" ]; then
    export PATH="$JAVA_HOME/bin:$PATH"
fi

OUT=build
rm -rf "$OUT"
mkdir -p "$OUT/gen" "$OUT/classes" "$OUT/dex"

echo "== resources"
"$BT/aapt2" compile --dir app/src/main/res -o "$OUT/res.zip"
"$BT/aapt2" link -o "$OUT/app-unsigned.apk" \
    -I "$ANDROID_JAR" \
    --manifest app/src/main/AndroidManifest.xml \
    -R "$OUT/res.zip" \
    --auto-add-overlay \
    --java "$OUT/gen" \
    --min-sdk-version 21 \
    --target-sdk-version 35 \
    --version-code 1 \
    --version-name 1.0

echo "== java"
find app/src/main/java "$OUT/gen" -name '*.java' > "$OUT/sources.txt"
"$JAVAC" -source 8 -target 8 -bootclasspath "$ANDROID_JAR" \
    -Xlint:-options -d "$OUT/classes" @"$OUT/sources.txt"

echo "== dex"
"$BT/d8" --lib "$ANDROID_JAR" --min-api 21 --output "$OUT/dex" \
    $(find "$OUT/classes" -name '*.class')

echo "== package"
python3 - "$OUT/app-unsigned.apk" "$OUT/dex/classes.dex" <<'PY'
import sys
import zipfile

apk, dex = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(apk, "a", zipfile.ZIP_DEFLATED) as bundle:
    bundle.write(dex, "classes.dex")
PY

"$BT/zipalign" -f 4 "$OUT/app-unsigned.apk" "$OUT/app-aligned.apk"

KEYSTORE="$HOME/.android/debug.keystore"
if [ ! -f "$KEYSTORE" ]; then
    mkdir -p "$(dirname "$KEYSTORE")"
    "$KEYTOOL" -genkeypair -keystore "$KEYSTORE" \
        -storepass android -keypass android \
        -alias androiddebugkey \
        -dname "CN=Android Debug,O=Android,C=US" \
        -keyalg RSA -keysize 2048 -validity 10000 >/dev/null 2>&1
fi

"$BT/apksigner" sign --ks "$KEYSTORE" \
    --ks-pass pass:android --key-pass pass:android \
    --out TapeMeasure.apk "$OUT/app-aligned.apk"
"$BT/apksigner" verify --print-certs TapeMeasure.apk
echo "APK: $(pwd)/TapeMeasure.apk"
