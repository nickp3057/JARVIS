#!/usr/bin/env bash
# Install librespot (Spotify Connect player) on the Surface for room music
# (speech/room_music.py). Run ON the Surface, from a real terminal (sudo):
#
#   ssh -t nick@10.0.0.73 'bash ~/jarvis/deploy/install-librespot.sh'
#
# What it does: installs Avahi (librespot finds your phone over mDNS), takes
# only the librespot binary out of raspotify's pinned .deb (no raspotify
# service is installed), puts it in ~/.local/bin, turns on ROOM_MUSIC in
# ~/jarvis/.env and restarts JARVIS. Then: Spotify on your phone > devices >
# "JARVIS Room", once.
set -euo pipefail

URL=https://github.com/dtcooper/raspotify/releases/download/0.48.4/raspotify_0.48.4.librespot.v0.8.0-99b6088_amd64.deb
SHA256=7b228feb0623bf0f9b65904961ad3ad9df8e1f4b07a002ab2388e1ee9385eeed

echo "→ Avahi (mDNS) for Spotify Connect discovery"
sudo apt-get install -y avahi-daemon libavahi-client3 libavahi-common3 libpulse0  # libpulse: librespot links it (no PulseAudio server needed)
sudo systemctl enable --now avahi-daemon

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
echo "→ downloading librespot 0.8.0 (raspotify 0.48.4)"
curl -fsSL -o "$work/r.deb" "$URL"
echo "$SHA256  $work/r.deb" | sha256sum -c -
dpkg-deb -x "$work/r.deb" "$work/x"
mkdir -p ~/.local/bin
install -m 755 "$work/x/usr/bin/librespot" ~/.local/bin/librespot
~/.local/bin/librespot --version

cd ~/jarvis
if grep -q '^ROOM_MUSIC=' .env; then
  sed -i 's/^ROOM_MUSIC=.*/ROOM_MUSIC=1/' .env
else
  printf '\nROOM_MUSIC=1\n' >> .env
fi
echo "→ restarting JARVIS"
sudo systemctl restart jarvis-api
echo "✓ Done. On your phone (home Wi-Fi): Spotify > devices icon > JARVIS Room, once."
