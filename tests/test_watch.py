import json
from pathlib import Path
import socket
import struct
import tempfile
import time
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
import zipfile

from watch_history import WatchHistory
from watch_import import documents, parse_export
from watch_protocol import SLEEP_DICTIONARY, TEMPERATURE_DICTIONARY, Watch, frame, sleep_sessions, stress_samples, temperature_page, tlv, uint
from watch_routes import GPX_NAMESPACE, decode_track, preview_track, save_gpx
from watch_strava import save_private, upload


START = 1_750_000_000


def track_bytes():
    header = bytearray(70)
    struct.pack_into("<BIddd", header, 32, 3, START, 170.0, 14.0, 0)
    for second, east, north, altitude in ((1, 4, 0, 12), (2, 8, 12, 30), (1, 0, -6, 28)):
        header.extend(struct.pack("<h2xff2xBh2x", second, east, north, 0, altitude))
    return bytes(header)


class WatchTest(unittest.TestCase):
    def test_busy_event_stream_yields(self):
        reader, writer = socket.socketpair()
        with reader, writer:
            watch = Watch(reader)
            seen = []
            watch.battery_event = seen.append
            writer.sendall(frame(b"\x00\x01\x27" + tlv((1, b"\x32"))) * 30)
            watch.read_events()
            self.assertEqual(seen, [50] * 8)
            watch.read_events()
            self.assertEqual(len(seen), 16)

    def test_fragment_survives_event_deadline(self):
        reader, writer = socket.socketpair()
        with reader, writer:
            watch = Watch(reader)
            seen = []
            watch.battery_event = seen.append
            writer.sendall(frame(b"\x01\x00\x01\x27"))
            watch.read_events()
            self.assertEqual(seen, [])
            writer.sendall(frame(b"\x03\x01" + tlv((1, b"\x32"))))
            watch.read_events()
            self.assertEqual(seen, [50])

    def test_invalid_battery_event_does_not_drop_following_updates(self):
        reader, writer = socket.socketpair()
        with reader, writer:
            watch = Watch(reader)
            seen = []
            watch.battery_event = seen.append
            writer.sendall(frame(b"\x00\x01\x27" + tlv((1, b"\xff")))
                           + frame(b"\x00\x01\x27" + tlv((1, b"\x32"))))
            watch.read_events()
            self.assertEqual(seen, [50])

    def test_oversized_archive_is_rejected_before_zip_parsing(self):
        with tempfile.TemporaryDirectory() as directory:
            export = Path(directory) / "export.zip"
            export.write_bytes(b"PK\x03\x04")
            with patch("watch_import.MAX_ARCHIVE", 3), patch("watch_import.zipfile.is_zipfile") as probe:
                with self.assertRaisesRegex(ValueError, "archive limit"):
                    list(documents(export))
                probe.assert_not_called()

    def test_oversized_zip_directory_is_rejected_before_reading_members(self):
        with tempfile.TemporaryDirectory() as directory:
            export = Path(directory) / "export.zip"
            with zipfile.ZipFile(export, "w") as archive:
                member = zipfile.ZipInfo("Health detail data/history.json")
                member.comment = b"a" * 200
                archive.writestr(member, "{}")
            with patch("watch_import.MAX_ZIP_METADATA", 128):
                with self.assertRaisesRegex(ValueError, "ZIP directory"):
                    list(documents(export))

    def test_health_wire_parsers(self):
        stress = bytearray(48 + 66 * 2)
        struct.pack_into(">H", stress, 10, 3)
        struct.pack_into(">II4xB", stress, 48, START, START + 30, 34)
        struct.pack_into(">II4xB", stress, 114, START + 90, START + 99, 255)
        self.assertEqual(stress_samples(stress, START, START + 120), [(START, 34)])

        stamp = START * 1000
        data = tlv((9, uint(400012430, 4)), (10, struct.pack(">d", 33.28)))
        entry = tlv((5, uint(stamp, 8)), (6, uint(stamp + 60_000, 8)), (0x87, tlv((0x88, data))))
        payload = b"\x01" + tlv((2, uint(TEMPERATURE_DICTIONARY, 3)), (0x83, tlv((0x84, entry))))
        self.assertEqual(temperature_page(payload, stamp, stamp + 120_000), ([(START, 33.28)], stamp + 60_001))

        header = struct.pack(">IIHH20x", 0, SLEEP_DICTIONARY, 1, 0)
        detail = struct.pack("<IB3x", 120 * 60, 1)
        breath = tlv((3, uint(700013886, 4)), (4, b"\x02"), (5, uint(14, 2)))
        summary = tlv((0x81, tlv((0x82, breath))))
        record = struct.pack(">IIBBHI16x", START, START + 7200, 1, 2, len(summary), len(detail))
        sleep = sleep_sessions(header + record + summary + detail, START, START + 86400)
        self.assertEqual(sleep[0]["sleepBreathRate"], 14)

    def test_track_decode_preview_and_private_export(self):
        track = decode_track(track_bytes())
        self.assertEqual(len(track), 3)
        self.assertEqual(track[1][0], START + 3)
        self.assertGreater(track[1][1], track[0][1])
        self.assertEqual(track[1][3], 30)
        self.assertEqual(len(preview_track(track, limit=2)), 2)
        with tempfile.TemporaryDirectory() as directory:
            target = save_gpx(Path(directory), START, track)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            parsed = ElementTree.parse(target)
            self.assertEqual(len(parsed.findall(f".//{{{GPX_NAMESPACE}}}trkpt")), 3)
            self.assertNotEqual(target, save_gpx(Path(directory), START, track))

    def test_huawei_import_is_repeatable_and_retains_native_stats(self):
        workout = {"type": 30001, "subType": 4, "startTime": START * 1000, "endTime": (START + 120) * 1000,
                   "summaryData": json.dumps({"totalDistance": 520, "totalCalories": 32000, "avgHeartRate": 110}),
                   "detailData": f"tp=lbs;lat=14.3;lon=60.1;t={START};\ntp=lbs;lat=14.4;lon=60.2;t={START + 6};"}
        health = {"startTime": START, "endTime": START + 7200, "samplePoints": [
            {"key": "SKIN_TEMPERATURE", "value": json.dumps({"skinTemperature": 33.2})},
            {"key": "STRESS", "value": json.dumps({"stressScore": 37})},
            {"key": "PROFESSIONAL_SLEEP_DEEP", "endTime": START + 3600},
            {"key": "PROFESSIONAL_SLEEP_SHALLOW", "startTime": START + 3600},
        ]}
        activity = {"sportDataUserData": [{"startTime": START, "sportBasicInfos": [{"steps": 6, "calorie": 500}]}]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            export = path / "test.zip"
            with zipfile.ZipFile(export, "w") as archive:
                archive.writestr("Motion path detail data/history.json", json.dumps([workout]))
                archive.writestr("Health detail data/history.json", json.dumps([health]))
                archive.writestr("Sport per minute/data.json", json.dumps([activity]))
                archive.writestr("Ignored directory/user.json", "{}")
            metrics, sleep, workouts, tracks, samples, skipped = parse_export(export)
            self.assertEqual(skipped, 0)
            self.assertEqual(workouts[START]["calories"], 32)
            self.assertEqual(len(tracks[START]), 2)
            archive = WatchHistory(path / "history.sqlite3")
            native_workout = {"start": START, "end": START + 110, "seconds": 110, "distance": 500, "hasRoute": False}
            archive.save_sessions("test", {"workoutHistory": [native_workout]})
            archive.save_metrics("test", "stress", [(START, 45)], "watch")
            for _ in range(2):
                archive.import_huawei("test", metrics, sleep, workouts, tracks, samples)
            archive.save_sessions("test", {"workoutHistory": [native_workout]})
            self.assertTrue(archive.workout("test", START)["hasRoute"])
            self.assertEqual(archive.workout("test", START)["distance"], 500)
            self.assertEqual(archive.workout("test", START)["averageHeartRate"], 110)
            self.assertEqual(len(archive.route("test", START)), 2)
            with archive.connect() as database:
                daily = archive.daily_rows(database, "test")
            self.assertEqual(len(daily), 1)
            self.assertEqual(daily[0]["sleepMinutes"], 120)
            self.assertEqual(daily[0]["stress"], 45)
            self.assertEqual(daily[0]["skinTemperature"], 33.2)
            self.assertEqual(daily[0]["steps"], 6)
            self.assertEqual(daily[0]["calories"], 0.5)

    def test_strava_sends_only_once_and_keeps_private_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            save_private(path / "strava.json", {"tokens": {"access_token": "synthetic",
                                                          "expires_at": int(time.time() + 3600)}})
            responses = [{"id": 43, "activity_id": None}, {"id": 43, "activity_id": 6}]
            with patch("watch_strava.request_json", side_effect=responses) as request:
                track = decode_track(track_bytes())
                self.assertEqual(upload(path, {"start": START}, track)["id"], 43)
                self.assertEqual(upload(path, {"start": START}, None, status_only=True)["activity_id"], 6)
                self.assertEqual(upload(path, {"start": START}, track)["activity_id"], 6)
                self.assertEqual(request.call_count, 2)
                self.assertIn(b'application/gpx+xml', request.call_args_list[0].kwargs["payload"])
                self.assertEqual(request.call_args_list[1].args[0], "/api/v3/uploads/43")
            self.assertEqual((path / "strava.json").stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
