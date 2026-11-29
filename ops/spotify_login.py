"""Connect JARVIS (Core on the Surface) to Nick's Spotify, from the Mac.

Core needs a Spotify developer app's Client ID/Secret and a signed-in token
to see and control playback (the iPad's island player, "play X", pause,
skip). The Surface has no browser for the sign-in, so this runs on the Mac:

    .venv/bin/python ops/spotify_login.py

1. Asks for the Client ID and Secret (developer.spotify.com > Dashboard >
   your app; its Redirect URI must be http://127.0.0.1:8888/callback).
2. Opens Spotify's sign-in in the browser; approve it.
3. Copies the token to the Surface's ~/jarvis/.spotify_cache, sets
   SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET in its .env (sent over SSH
   stdin, never on a command line) and restarts JARVIS.
"""
from __future__ import annotations

import getpass
import os
import shlex
from pathlib import Path
import subprocess
import sys
import tempfile

HOST = os.getenv("SURFACE", "nick@10.0.0.73")
REDIRECT = "http://127.0.0.1:8888/callback"
SCOPES = "user-modify-playback-state user-read-playback-state user-read-currently-playing"

_REMOTE = r'''
set -e
cd ~/jarvis
read -r ID
read -r SECRET
install -m 600 /dev/stdin .spotify_cache
cp .env .env.bak-spotify
for pair in "SPOTIFY_CLIENT_ID=$ID" "SPOTIFY_CLIENT_SECRET=$SECRET"; do
  key=${pair%%=*}
  grep -v "^$key=" .env > .env.tmp || true
  printf '%s\n' "$pair" >> .env.tmp
  mv .env.tmp .env
done
chmod 600 .env
sudo -n systemctl restart jarvis-api
echo "✓ Surface: Spotify keys + token saved, JARVIS restarted"
'''


def main() -> int:
    try:
        import spotipy
        from spotipy.oauth2 import SpotifyOAuth
    except ImportError:
        print("spotipy missing: .venv/bin/pip install -r requirements.txt", file=sys.stderr)
        return 1
    client_id = input("Spotify Client ID: ").strip()
    secret = getpass.getpass("Spotify Client Secret (hidden): ").strip()
    if not client_id or not secret:
        print("Both are needed.", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        cache = Path(tmp) / "spotify_cache"
        auth = SpotifyOAuth(client_id=client_id, client_secret=secret, redirect_uri=REDIRECT,
                            scope=SCOPES, cache_path=str(cache), open_browser=True)
        print("→ opening Spotify's sign-in in your browser…")
        me = spotipy.Spotify(auth_manager=auth).current_user()
        print(f"✓ signed in as {me.get('display_name') or me.get('id')}")
        payload = f"{client_id}\n{secret}\n".encode() + cache.read_bytes()
        result = subprocess.run(["ssh", HOST, "bash -c " + shlex.quote(_REMOTE)], input=payload)
        return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
