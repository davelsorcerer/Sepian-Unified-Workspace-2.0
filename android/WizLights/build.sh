#!/usr/bin/env bash
# Build HoMoRainbow.apk without Gradle, using the Android SDK build-tools.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOLCHAIN="$ROOT/../../../android-toolchain"
if [ -z "${ANDROID_HOME:-}" ] && [ -d "$TOOLCHAIN/sdk" ]; then
    ANDROID_HOME="$TOOLCHAIN/sdk"
fi
if [ -z "${JAVA_HOME:-}" ] && [ -x "$TOOLCHAIN/jdk/bin/javac" ]; then
    JAVA_HOME="$TOOLCHAIN/jdk"
fi
SDK="${ANDROID_HOME:-$HOME/Android/Sdk}"
JAVA_HOME="${JAVA_HOME:-$HOME/Android/android-studio/jbr}"
MIN_SDK=24

if [ ! -x "$JAVA_HOME/bin/javac" ]; then
    echo "No JDK found at $JAVA_HOME (set JAVA_HOME)." >&2
    exit 1
fi
if [ ! -d "$SDK/build-tools" ]; then
    echo "No Android SDK build-tools found at $SDK (set ANDROID_HOME)." >&2
    exit 1
fi

BT="$(find "$SDK/build-tools" -mindepth 1 -maxdepth 1 -type d | sort -V | tail -1)"
PLATFORM_DIR="$(find "$SDK/platforms" -mindepth 1 -maxdepth 1 -type d -name 'android-*' | sort -V | tail -1)"
PLATFORM="$PLATFORM_DIR/android.jar"
TARGET_SDK="${PLATFORM_DIR##*android-}"
export PATH="$JAVA_HOME/bin:$PATH"

rm -rf "$ROOT/build"
mkdir -p "$ROOT/build/classes" "$ROOT/build/dex" "$ROOT/build/gen" "$ROOT/dist"

find "$ROOT/src" -name '*.java' > "$ROOT/build/sources.txt"
"$BT/aapt2" compile --dir "$ROOT/res" -o "$ROOT/build/resources.zip"
"$BT/aapt2" link -o "$ROOT/build/unsigned.apk" -I "$PLATFORM" \
    --manifest "$ROOT/AndroidManifest.xml" -R "$ROOT/build/resources.zip" \
    --auto-add-overlay --min-sdk-version "$MIN_SDK" --target-sdk-version "$TARGET_SDK" \
    --version-code 9 --version-name 1.8 \
    --java "$ROOT/build/gen"

find "$ROOT/build/gen" -name '*.java' >> "$ROOT/build/sources.txt"
"$JAVA_HOME/bin/javac" --release 11 -classpath "$PLATFORM" \
    -d "$ROOT/build/classes" @"$ROOT/build/sources.txt"

"$BT/d8" --lib "$PLATFORM" --min-api "$MIN_SDK" \
    --output "$ROOT/build/dex" $(find "$ROOT/build/classes" -name '*.class')

python3 - "$ROOT/build/unsigned.apk" "$ROOT/build/dex/classes.dex" <<'PY'
import sys, zipfile
apk, dex = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(apk, 'a', zipfile.ZIP_DEFLATED) as bundle:
    bundle.write(dex, 'classes.dex')
PY

"$BT/zipalign" -f 4 "$ROOT/build/unsigned.apk" "$ROOT/build/aligned.apk"

KEYSTORE="$ROOT/keys/debug.keystore"
if [ ! -f "$KEYSTORE" ]; then
    mkdir -p "$ROOT/keys"
    "$JAVA_HOME/bin/keytool" -genkeypair -keystore "$KEYSTORE" -storepass android \
        -alias androiddebugkey -keypass android -keyalg RSA -keysize 2048 \
        -validity 10000 -dname "CN=Android Debug,O=Android,C=US"
fi

"$BT/apksigner" sign --ks "$KEYSTORE" --ks-pass pass:android --key-pass pass:android \
    --ks-key-alias androiddebugkey --out "$ROOT/dist/HoMoRainbow.apk" \
    "$ROOT/build/aligned.apk"

"$BT/apksigner" verify --print-certs "$ROOT/dist/HoMoRainbow.apk"

# The public downloads page (/downloads) links /static/homo-rainbow.apk.
WEB_APK="$ROOT/../../web/homo-rainbow.apk"
if [ -d "$(dirname "$WEB_APK")" ]; then
    cp "$ROOT/dist/HoMoRainbow.apk" "$WEB_APK"
    echo "Web copy: $WEB_APK"
fi

"$BT/aapt2" dump badging "$ROOT/dist/HoMoRainbow.apk" | sed -n '1,12p'
ls -lh "$ROOT/dist/HoMoRainbow.apk"
