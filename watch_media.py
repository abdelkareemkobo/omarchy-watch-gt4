"""Bridge the watch's Music remote to Omarchy's active media player."""

import json
import re
import subprocess

from watch_protocol import OK, ProtocolError, fields, tlv, uint

MUSIC = 0x25
MAX_VOLUME = 100
TRANSPORT = {1: "play", 2: "pause", 3: "previous", 4: "next"}


def command(*argv):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=0.8)
        if result.returncode == 0:
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def desktop_player():
    try:
        player = json.loads(command("omarchy-shell", "media", "status") or "{}")
        return player if isinstance(player, dict) else {}
    except ValueError:
        return {}


def desktop_volume():
    result = command("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@")
    match = re.match(r"Volume:\s+(\d+(?:\.\d+)?)", result or "")
    if not match:
        return None
    return 0 if "[MUTED]" in result else min(MAX_VOLUME, round(float(match[1]) * MAX_VOLUME))


def set_volume(button, absolute):
    if absolute is not None:
        setting = f"{min(MAX_VOLUME, absolute)}%"
    else:
        setting = "5%+" if button == 5 else "5%-"
    return command("wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", setting) is not None


def track_text(value):
    return str(value or "").encode("utf-8")[:100].decode("utf-8", errors="ignore").encode("utf-8")


class WatchMedia:
    def __init__(self, watch):
        self.watch = watch
        self.supported = None
        self.last_info = None
        self.acknowledged = False
        self.opened = False
        self.actions = 0
        self.last_action = ""

    def initialize(self):
        requested = bytes((1, 2, 3))
        query = tlv((0x81, tlv((2, uint(MUSIC)), (3, requested))))
        try:
            reply = dict(self.watch.request(1, 3, query, timeout=2))
            support = dict(fields(reply.get(0x81, b""))).get(4, b"")
            self.supported = len(support) > 1 and support[1] == 1
        except (TimeoutError, ProtocolError):
            # The watch can also announce support by opening its Music remote.
            return

    def send(self, code, payload):
        self.watch.connection.settimeout(0.7)
        self.watch.send(MUSIC, code, payload)

    def refresh(self, force=False):
        if not self.supported and not self.opened:
            return
        player = desktop_player()
        volume = desktop_volume() or 0
        state = 3 if player.get("playing") else 2 if player.get("hasMedia") else 1 if player.get("hasPlayer") else 0
        info = (track_text(player.get("artist")), track_text(player.get("title")), state, volume)
        if force or info != self.last_info:
            artist, title, state, volume = info
            self.send(2, tlv((1, artist), (2, title), (3, uint(state)), (4, uint(MAX_VOLUME)), (5, uint(volume))))
            self.last_info = info

    def handle(self, code, values):
        args = dict(values)
        status = args.get(0x7f)
        if code == 2:
            if status and int.from_bytes(status, "big") == OK:
                self.acknowledged = True
            return
        if code == 1 and (status is None or int.from_bytes(status, "big") == OK):
            self.opened = True
            self.ack(1, True)
            self.refresh(force=True)
            return
        if code != 3 or status is not None:
            return
        raw_button = args.get(1, b"")
        raw_volume = args.get(2, b"")
        button = raw_button[-1] if raw_button else 0
        absolute = raw_volume[-1] if raw_volume else None
        if button in (64, 100) and absolute is None:
            return
        action = TRANSPORT.get(button, "")
        handled = bool(action or button in (5, 6) or absolute is not None)
        ok = handled
        if action:
            ok = command("omarchy-shell", "media", action) == "ok"
        if button in (5, 6) or absolute is not None:
            ok = set_volume(button, absolute) and ok
            action = action or "volume"
        self.opened = True
        self.ack(3, ok)
        if ok:
            self.actions += 1
            self.last_action = action
        # The next idle refresh reads the state after Linux processes the command.
        self.last_info = None

    def ack(self, code, ok):
        self.send(code, tlv((0x7f, uint(OK if ok else 0, 4))))
