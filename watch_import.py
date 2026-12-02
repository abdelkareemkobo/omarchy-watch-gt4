"""Read selected Huawei Health export records without extracting archives."""

from collections import defaultdict
from datetime import datetime
from io import BufferedReader
import json
import math
import os
from pathlib import Path
import zipfile


MAX_MEMBER = 128 * 1024 * 1024
MAX_TOTAL = 256 * 1024 * 1024
MAX_ARCHIVE = 512 * 1024 * 1024
MAX_ZIP_METADATA = 4 * 1024 * 1024
HEALTH_FILES = ("health detail data", "motion path detail", "sample sequence data", "sport per minute")
STAGES = {
    "PROFESSIONAL_SLEEP_SHALLOW": "light", "PROFESSIONAL_SLEEP_DEEP": "deep",
    "PROFESSIONAL_SLEEP_DREAM": "rem", "PROFESSIONAL_SLEEP_WAKE": "awake", "PROFESSIONAL_SLEEP_NOON": "nap",
}
METRICS = {
    "STRESS_DATA": ("stress", 1, 100, ("score", "stress", "value")),
    "STRESS": ("stress", 1, 100, ("stressScore", "score", "value")),
    "SKIN_TEMPERATURE": ("skinTemperature", 20, 45, ("skinTemperature", "value")),
    "BLOOD_OXYGEN_SATURATION": ("oxygen", 50, 100, ("avgSaturation", "averageSaturation", "spo2", "saturation")),
    "DATA_POINT_DYNAMIC_HEARTRATE": ("heartRate", 25, 250, ("heartRate", "value")),
    "DYNAMIC_HEART_RATE": ("heartRate", 25, 250, ("heartRate", "value")),
}
SLEEP_METRICS = {
    "avgBreathRate": ("sleepBreathRate", 1, 80), "minBreathRate": ("sleepBreathMin", 1, 80),
    "maxBreathRate": ("sleepBreathMax", 1, 80), "rdi": ("sleepBreathingIndex", 0, 100),
}
SPORT_TYPES = {2: 4, 3: 3, 4: 1, 5: 2, 9: 8, 101: 5, 102: 6, 103: 7, 104: 8,
               111: 134, 112: 135, 114: 137, 115: 138, 117: 140, 118: 11, 281: 13, 282: 14}


def numeric(value, low, high):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) and low <= result <= high else None


def epoch(value):
    stamp = numeric(value, 1, 4_294_967_295_999)
    if stamp is not None:
        if stamp >= 100_000_000_000:
            stamp /= 1000
        return int(stamp) if 946_684_800 <= stamp <= 0xffffffff else None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is not None:
                return epoch(parsed.timestamp())
        except (ValueError, OverflowError):
            pass
    return None


def embedded(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, RecursionError):
            return value
    return value


def objects(document):
    if isinstance(document, list):
        yield from (record for record in document if isinstance(record, dict))
    elif isinstance(document, dict):
        yield document


def array_objects(value):
    if isinstance(value, list):
        yield from objects(value)


class ExportStream(BufferedReader):
    limit_metadata = True

    def read(self, size=-1):
        if not self.limit_metadata:
            return super().read(size)
        # ZipFile loads the central directory in one read before it counts entries.
        if size > MAX_ZIP_METADATA:
            raise ValueError("Huawei ZIP directory exceeds the import size limit")
        data = super().read(MAX_ZIP_METADATA + 1 if size < 0 else size)
        if len(data) > MAX_ZIP_METADATA:
            raise ValueError("Huawei ZIP directory exceeds the import size limit")
        return data


def documents(path):
    with ExportStream(path.open("rb", buffering=0)) as stream:
        if os.fstat(stream.fileno()).st_size > MAX_ARCHIVE:
            raise ValueError("Huawei export exceeds the 512 MiB archive limit")
        if zipfile.is_zipfile(stream):
            yield from zip_documents(stream)
            return
        if path.suffix.lower() not in (".json", ".dat"):
            raise ValueError("Choose a Huawei Health ZIP or JSON export")
        stream.limit_metadata = False
        stream.seek(0)
        data = stream.read(MAX_MEMBER + 1)
        if len(data) > MAX_MEMBER:
            raise ValueError("Huawei export file exceeds the import size limit")
        yield json.loads(data)


def zip_documents(stream):
    with zipfile.ZipFile(stream) as archive:
        stream.limit_metadata = False
        members = archive.infolist()
        if len(members) > 2000:
            raise ValueError("Huawei export contains too many files")
        selected = []
        for member in members:
            name = member.filename.replace("\\", "/").lower()
            if not member.is_dir() and name.endswith((".json", ".dat")) and any(key in name for key in HEALTH_FILES):
                selected.append(member)
        if not selected:
            raise ValueError("No Huawei Health history files were found in this archive")
        if sum(member.file_size for member in selected) > MAX_TOTAL:
            raise ValueError("Huawei export exceeds the total import size limit")
        for member in selected:
            if member.file_size > MAX_MEMBER:
                raise ValueError("Huawei export contains a file larger than the import size limit")
            with archive.open(member) as stream:
                data = stream.read(MAX_MEMBER + 1)
            if len(data) > MAX_MEMBER:
                raise ValueError("Huawei export contains a file larger than the import size limit")
            try:
                yield json.loads(data)
            except (ValueError, UnicodeError, RecursionError):
                yield None


def route_from_workout(text, begin, finish):
    route = {}
    for line in text.splitlines() if isinstance(text, str) else ():
        if not line.startswith("tp=lbs;"):
            continue
        fields = dict(field.split("=", 1) for field in line.split(";") if "=" in field)
        stamp = epoch(fields.get("t"))
        latitude = numeric(fields.get("lat"), -90, 90)
        longitude = numeric(fields.get("lon"), -180, 180)
        altitude = numeric(fields.get("alt"), -12000, 10000)
        if stamp is not None and begin - 60 <= stamp <= finish + 60 and latitude is not None and longitude is not None:
            route.setdefault(stamp, [stamp, latitude, longitude, altitude, False])
    return [route[key] for key in sorted(route)] if len(route) > 1 else []


def merge_sleep(stages):
    group = []
    latest = 0
    for begin, end, stage in sorted(stages):
        if group and (begin - latest > 45 * 60 or begin - group[0][0] >= 24 * 3600):
            yield sleep_record(group)
            group = []
        group.append((begin, end, stage))
        latest = max(latest, end)
    if group:
        yield sleep_record(group)


def sleep_record(group):
    durations = defaultdict(int)
    covered = 0
    for begin, end, stage in group:
        durations[stage] += max(0, end - max(covered, begin))
        covered = max(covered, end)
    minutes = {stage: seconds // 60 for stage, seconds in durations.items()}
    return {"start": group[0][0], "end": covered, "stages": minutes,
            "minutes": sum(value for stage, value in minutes.items() if stage != "awake")}


def activity_samples(entries):
    for entry in array_objects(entries):
        stamp = epoch(entry.get("startTime"))
        if not stamp:
            continue
        stamp -= stamp % 60
        for item in array_objects(entry.get("sportBasicInfos")):
            steps = numeric(item.get("steps", 0), 0, 400)
            distance = numeric(item.get("distance", 0), 0, 1000)
            calories = numeric(item.get("calorie", 0), 0, 60_000)
            if None not in (steps, distance, calories) and any((steps, distance, calories)) and stamp <= 0xffffffff:
                yield stamp, (steps, calories / 1000, distance)
            stamp += 60 * round(numeric(item.get("duration"), 1, 60) or 1)


def parse_export(path):
    metrics, workouts, tracks, stages, sleep_scores, samples = {}, {}, {}, set(), {}, {}
    skipped_files = 0
    for document in documents(Path(path)):
        if document is None:
            skipped_files += 1
            continue
        for record in objects(document):
            begin, finish = epoch(record.get("startTime")), epoch(record.get("endTime"))
            samples.update(activity_samples(record.get("sportDataUserData")))
            points = record.get("samplePoints")
            if isinstance(points, list):
                for point in objects(points):
                    key = point.get("key")
                    if not isinstance(key, str):
                        continue
                    stamp = epoch(point.get("startTime")) or begin
                    end = epoch(point.get("endTime")) or finish
                    if stamp and end and 0 < end - stamp <= 24 * 3600 and key in STAGES:
                        stages.add((stamp, end, STAGES[key]))
                    if stamp and key in METRICS:
                        kind, low, high, keys = METRICS[key]
                        value = embedded(point.get("value"))
                        if isinstance(value, dict):
                            value = next((value[name] for name in keys if name in value), None)
                        value = numeric(value, low, high)
                        if value is not None:
                            metrics[(stamp, kind)] = value
            if not begin or not finish or finish <= begin:
                continue
            summary = embedded(record.get("summaryData"))
            if not isinstance(summary, dict):
                summary = {}
            if str(record.get("type")) == "700013":
                score = numeric(summary.get("sleepScore"), 1, 100)
                if score is not None:
                    sleep_scores[begin] = (finish, int(score))
                for field, (kind, low, high) in SLEEP_METRICS.items():
                    value = numeric(summary.get(field), low, high)
                    if value is not None:
                        metrics[(finish, kind)] = value
            if str(record.get("type")) != "30001":
                continue
            workout = {"start": begin, "end": finish, "seconds": finish - begin}
            sport = numeric(record.get("subType"), 1, 9999)
            if sport in SPORT_TYPES:
                workout["type"] = SPORT_TYPES[sport]
            for field, source, maximum, divisor in (
                ("seconds", "totalTime", 7 * 86400 * 1000, 1000),
                ("distance", "totalDistance", 2_000_000, 1), ("calories", "totalCalories", 50_000_000, 1000),
                ("steps", "totalSteps", 300_000, 1), ("averageHeartRate", "avgHeartRate", 250, 1),
                ("lowestHeartRate", "minHeartRate", 250, 1), ("peakHeartRate", "maxHeartRate", 250, 1),
            ):
                value = numeric(summary.get(source), 1 if field == "seconds" else 0, maximum)
                if value is not None:
                    workout[field] = round(value / divisor)
            track = route_from_workout(record.get("detailData"), begin, finish)
            if track:
                workout["hasRoute"] = True
                tracks[begin] = track
            workouts[begin] = workout
    sleep = list(merge_sleep(stages))
    for session in sleep:
        if session["start"] in sleep_scores:
            session["score"] = sleep_scores[session["start"]][1]
    if not (sleep or workouts or metrics or samples):
        raise ValueError("No supported Huawei Health records were found")
    return metrics, sleep, workouts, tracks, samples, skipped_files
