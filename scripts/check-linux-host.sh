#!/usr/bin/env bash
# Open a UsageLoop Linux archive on another distribution, as a normal user would.
#
#     docker run --rm -v "$PWD:/repo:ro" -v "$PWD/dist:/package:ro" archlinux:latest \
#       bash /repo/scripts/check-linux-host.sh /package
#
# Runs as root in a throwaway container. The bundle borrows the host's font
# libraries, so a distribution can break a published archive without any change
# here. Arch's fontconfig 2.19 did that to 1.8.2 and 1.8.3.
set -euo pipefail
package="$1"
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. /etc/os-release

# What a desktop already has, plus node to stand in for an npm-installed Codex.
case "$ID" in
  arch)
    pacman -Syu --noconfirm --needed fontconfig freetype2 ttf-dejavu noto-fonts-cjk \
      libglvnd libxcb wayland libdrm hicolor-icon-theme xorg-server-xvfb xorg-xauth python nodejs
    pacman -Q glibc fontconfig freetype2 expat ;;
  fedora)
    dnf install -y -q fontconfig freetype dejavu-sans-fonts google-noto-sans-cjk-fonts \
      libglvnd-egl libglvnd-glx libglvnd-opengl libwayland-client libwayland-cursor libwayland-egl \
      libdrm hicolor-icon-theme xorg-x11-server-Xvfb xorg-x11-xauth python3 nodejs tar gzip util-linux
    rpm -q glibc fontconfig freetype expat ;;
  opensuse-tumbleweed)
    zypper -n -q install fontconfig libfreetype6 dejavu-fonts google-noto-sans-cjk-fonts \
      libglvnd Mesa-libEGL1 libwayland-client0 libwayland-cursor0 libwayland-egl1 libdrm2 \
      hicolor-icon-theme xvfb-run xorg-x11-server-Xvfb xauth python3 nodejs-default tar gzip util-linux shadow
    rpm -q glibc fontconfig libfreetype6 libexpat1 ;;
  ubuntu|debian)
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends fontconfig libfreetype6 fonts-dejavu-core fonts-noto-cjk \
      libegl1 libgl1 libopengl0 libwayland-client0 libwayland-cursor0 libwayland-egl1 libdrm2 \
      hicolor-icon-theme xvfb xauth python3 nodejs
    dpkg-query -W libc6 libfontconfig1 libfreetype6 libexpat1 ;;
  *) echo "Add the desktop packages for $ID first." >&2; exit 1 ;;
esac

work="$(mktemp -d)"
tar -xzf "$package"/UsageLoop-*-linux-x86_64.tar.gz -C "$work"
app="$(echo "$work"/UsageLoop-*-linux-x86_64/UsageLoop)"
useradd -m sample
mkdir "$work/evidence"
chown -R sample "$work"

echo "== The host's font libraries beside the bundle"
python3 "$repo/scripts/check_linux_bundle.py" "$app" --host

echo "== Every packaged page in all languages"
su sample -c "QT_QPA_PLATFORM=xcb xvfb-run -a -s '-screen 0 1600x1000x24' '$app/UsageLoop' --ui-acceptance '$work/evidence'" 2>&1 | tee "$work/app.log"
python3 - "$work/evidence/acceptance.json" <<'PY'
import json, sys
report = json.load(open(sys.argv[1]))
assert report["passed"] and report["qt_platform"] == "xcb", report
assert report["languages"][-1]["japanese_glyphs"] > 0, report
PY
if grep -i fontconfig "$work/app.log"; then echo 'fontconfig complained.'; exit 1; fi

echo "== A program UsageLoop starts"
# Codex installed with npm is a node script. This one only answers --version.
cat > "$work/codex" <<'JS'
#!/usr/bin/env node
require("fs").appendFileSync(__dirname + "/evidence/child.txt",
  "library path: " + (process.env.LD_LIBRARY_PATH || "the host's own") + "\n");
if (process.argv.includes("--version")) console.log("codex-cli 9.9.9"); else process.exit(3);
JS
chmod 755 "$work/codex"
su sample -c "QT_QPA_PLATFORM=offscreen USAGELOOP_CODEX_EXECUTABLE='$work/codex' timeout 60 '$app/UsageLoop' --background" > "$work/child.log" 2>&1 &
for _ in $(seq 60); do [ -s "$work/evidence/child.txt" ] && break; sleep 1; done
pkill -u sample || true
if ! grep -qx "library path: the host's own" "$work/evidence/child.txt"; then
  echo "node didn't run as it would from a terminal:"; cat "$work/evidence/child.txt" "$work/child.log" || true; exit 1
fi
echo "Opened on $PRETTY_NAME."
