"""Decode the watch's outdoor track and export a GPX 1.1 file."""

from datetime import datetime, timezone
import math
import os
import struct
from xml.etree import ElementTree as ET

from watch_protocol import ProtocolError

DOWNLOAD_LIMIT = 2 * 1024 * 1024
EARTH_RADIUS = 6_378_245
GPX_NAMESPACE = "http://www.topografix.com/GPX/1/1"


def decode_track(data):
    if len(data) < 62 or len(data) > DOWNLOAD_LIMIT:
        raise ProtocolError("Watch did not return a GPS track")
    altitude_present = data[32] & 3 == 3
    offset, width = (70, 19) if altitude_present else (62, 15)
    if len(data) < offset or (len(data) - offset) % width:
        raise ProtocolError("Watch returned a truncated GPS track")
    stamp, longitude, latitude = struct.unpack_from("<Idd", data, 33)
    if not stamp or not (abs(latitude) <= 90 and abs(longitude) <= 180):
        raise ProtocolError("Watch returned an invalid GPS track origin")
    latitude_scale = math.degrees(1 / EARTH_RADIUS)
    longitude_scale = latitude_scale / max(1e-6, math.cos(math.radians(latitude)))
    track = []
    while offset < len(data):
        elapsed, east, north, paused = struct.unpack_from("<h2xff2xB", data, offset)
        if elapsed >= 0:
            stamp += elapsed
        latitude += north * latitude_scale
        longitude += east * longitude_scale
        if not math.isfinite(longitude) or not -90 <= latitude <= 90:
            raise ProtocolError("Watch returned an invalid GPS point")
        altitude = struct.unpack_from("<h", data, offset + 15)[0] if altitude_present else None
        longitude = (longitude + 180) % 360 - 180
        track.append([stamp, round(latitude, 7), round(longitude, 7), altitude, paused == 1])
        offset += width
    if len(track) < 2:
        raise ProtocolError("Workout contains fewer than two GPS points")
    return track


def preview_track(track, limit=400):
    count = min(len(track), max(2, limit))
    points = track if len(track) <= count else (
        track[index * (len(track) - 1) // (count - 1)] for index in range(count)
    )
    return [[point[1], point[2]] for point in points]


def gpx(track, stamps=True):
    root = ET.Element("gpx", {"version": "1.1", "creator": "Watch GT 4 for Omarchy", "xmlns": GPX_NAMESPACE})
    route = ET.SubElement(root, "trk")
    segment = ET.SubElement(route, "trkseg")
    for stamp, latitude, longitude, altitude, paused in track:
        if paused and len(segment):
            segment = ET.SubElement(route, "trkseg")
        point = ET.SubElement(segment, "trkpt", {"lat": str(latitude), "lon": str(longitude)})
        if altitude is not None:
            ET.SubElement(point, "ele").text = str(altitude)
        if stamps:
            ET.SubElement(point, "time").text = datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace("+00:00", "Z")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def save_gpx(directory, start, track):
    directory.mkdir(parents=True, exist_ok=True)
    label = datetime.fromtimestamp(start).strftime("Watch GT 4 %Y-%m-%d %H%M%S")
    suffix = 1
    while True:
        name = label if suffix == 1 else f"{label} ({suffix})"
        path = directory / f"{name}.gpx"
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            break
        except FileExistsError:
            suffix += 1
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(gpx(track))
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path
