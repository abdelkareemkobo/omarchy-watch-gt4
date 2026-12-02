"""Private local history and CSV exports for the Watch GT 4."""

from contextlib import contextmanager
import csv
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory


SCHEMA = """
CREATE TABLE IF NOT EXISTS activity (
    device TEXT NOT NULL,
    day TEXT NOT NULL,
    observed_at INTEGER NOT NULL,
    steps INTEGER,
    calories INTEGER,
    distance INTEGER,
    PRIMARY KEY (device, day)
);
CREATE TABLE IF NOT EXISTS samples (
    device TEXT NOT NULL,
    stamp INTEGER NOT NULL,
    day TEXT NOT NULL,
    steps INTEGER,
    calories INTEGER,
    distance INTEGER,
    heart_rate INTEGER,
    oxygen INTEGER,
    PRIMARY KEY (device, stamp)
);
CREATE INDEX IF NOT EXISTS samples_by_day ON samples (device, day);
CREATE TABLE IF NOT EXISTS sampled_days (
    device TEXT NOT NULL,
    day TEXT NOT NULL,
    PRIMARY KEY (device, day)
);
CREATE TABLE IF NOT EXISTS sleep (
    device TEXT NOT NULL, start INTEGER NOT NULL, day TEXT NOT NULL, record TEXT NOT NULL,
    PRIMARY KEY (device, start)
);
CREATE TABLE IF NOT EXISTS workouts (
    device TEXT NOT NULL, start INTEGER NOT NULL, day TEXT NOT NULL, record TEXT NOT NULL,
    PRIMARY KEY (device, start)
);
CREATE TABLE IF NOT EXISTS routes (
    device TEXT NOT NULL, start INTEGER NOT NULL, track TEXT NOT NULL,
    PRIMARY KEY (device, start)
);
CREATE TABLE IF NOT EXISTS metrics (
    device TEXT NOT NULL, stamp INTEGER NOT NULL, day TEXT NOT NULL, kind TEXT NOT NULL, value REAL NOT NULL,
    source TEXT NOT NULL, PRIMARY KEY (device, stamp, kind)
);
CREATE INDEX IF NOT EXISTS metrics_by_day ON metrics (device, day);
"""

ACTIVITY_FIELDS = ("steps", "calories", "distance")
SLEEP_STAGES = ("light", "deep", "rem", "awake", "nap")
WORKOUT_COLUMNS = (
    ("type", "sport_code"), ("seconds", "active_seconds"), ("distance", "distance_m"),
    ("calories", "active_kcal"), ("steps", "steps"),
    ("averageHeartRate", "avg_heart_rate_bpm"), ("lowestHeartRate", "lowest_heart_rate_bpm"),
    ("peakHeartRate", "peak_heart_rate_bpm"),
    ("elevationGain", "elevation_gain_m"), ("elevationLoss", "elevation_loss_m"),
    ("trainingLoad", "training_load"), ("aerobicEffect", "aerobic_effect"),
    ("anaerobicEffect", "anaerobic_effect"), ("recoveryMinutes", "recovery_minutes"),
)


def local_day(stamp):
    return datetime.fromtimestamp(stamp).date().isoformat()


def timestamp(stamp):
    return datetime.fromtimestamp(stamp).astimezone().isoformat(timespec="seconds")


class WatchHistory:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(descriptor)
        database = sqlite3.connect(self.path, timeout=3)
        try:
            database.executescript(SCHEMA)
            with database:
                yield database
        finally:
            database.close()

    def save_fitness(self, device, stamp, totals, samples=(), complete_day=None):
        with self.connect() as database:
            if totals:
                database.execute("""
                    INSERT INTO activity VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (device, day) DO UPDATE SET
                        observed_at=excluded.observed_at,
                        steps=coalesce(excluded.steps, activity.steps),
                        calories=coalesce(excluded.calories, activity.calories),
                        distance=coalesce(excluded.distance, activity.distance)
                    WHERE excluded.observed_at >= activity.observed_at
                    """, (device, local_day(stamp), stamp, *(totals.get(field) for field in ACTIVITY_FIELDS)))
            database.executemany("""
                INSERT INTO samples VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (device, stamp) DO UPDATE SET
                    steps=coalesce(excluded.steps, samples.steps),
                    calories=coalesce(excluded.calories, samples.calories),
                    distance=coalesce(excluded.distance, samples.distance),
                    heart_rate=coalesce(excluded.heart_rate, samples.heart_rate),
                    oxygen=coalesce(excluded.oxygen, samples.oxygen)
                """, ((device, minute, local_day(minute), *(sample.get(field) for field in ACTIVITY_FIELDS),
                       sample.get("heartRate"), sample.get("oxygen")) for minute, sample in samples))
            if complete_day is not None:
                database.execute("INSERT OR IGNORE INTO sampled_days VALUES (?, ?)", (device, complete_day))

    def next_backfill_day(self, device, today):
        with self.connect() as database:
            complete = {row[0] for row in database.execute(
                "SELECT day FROM sampled_days WHERE device=? AND day>=?",
                (device, (today - timedelta(days=6)).isoformat()))}
        for offset in range(1, 7):
            candidate = today - timedelta(days=offset)
            if candidate.isoformat() not in complete:
                return candidate
        return None

    def save_sessions(self, device, readings):
        with self.connect() as database:
            database.executemany("""
                DELETE FROM sleep WHERE device=? AND start!=? AND start < ? AND json_extract(record, '$.end') > ?
                AND json_extract(record, '$.imported')=1
                """, ((device, row["start"], row["end"], row["start"]) for row in readings.get("sleepHistory", ())))
            for key, table, day_field in (("sleepHistory", "sleep", "end"), ("workoutHistory", "workouts", "start")):
                # The table names are fixed above. Merge fields so a later basic record preserves details.
                database.executemany(f"""
                    INSERT INTO {table} VALUES (?, ?, ?, ?)
                    ON CONFLICT (device, start) DO UPDATE SET
                        day=excluded.day, record=json_patch({table}.record, excluded.record)
                    """, ((device, row["start"], local_day(row[day_field]),
                           json.dumps(dict(row, imported=False) if key == "sleepHistory" else row))
                          for row in readings.get(key, ())))
            database.executemany(
                "INSERT OR REPLACE INTO metrics VALUES (?, ?, ?, ?, ?, 'watch')",
                ((device, row["end"], local_day(row["end"]), kind, row[kind])
                 for row in readings.get("sleepHistory", ())
                 for kind in ("sleepBreathRate", "sleepBreathMin", "sleepBreathMax", "sleepBreathingIndex")
                 if kind in row))
            database.executemany("""
                UPDATE workouts SET record=json_set(record, '$.hasRoute', json('true'))
                WHERE device=? AND start=? AND EXISTS (SELECT 1 FROM routes WHERE device=? AND start=?)
                """, ((device, row["start"], device, row["start"]) for row in readings.get("workoutHistory", ())))

    def workout(self, device, start):
        with self.connect() as database:
            row = database.execute("SELECT record FROM workouts WHERE device=? AND start=?", (device, start)).fetchone()
        return json.loads(row[0]) if row else None

    def route(self, device, start):
        with self.connect() as database:
            row = database.execute("SELECT track FROM routes WHERE device=? AND start=?", (device, start)).fetchone()
        return json.loads(row[0]) if row else None

    def save_route(self, device, start, track):
        with self.connect() as database:
            database.execute("INSERT OR REPLACE INTO routes VALUES (?, ?, ?)", (device, start, json.dumps(track)))

    def save_metrics(self, device, kind, values, source):
        with self.connect() as database:
            database.executemany("INSERT OR REPLACE INTO metrics VALUES (?, ?, ?, ?, ?, ?)",
                                 ((device, stamp, local_day(stamp), kind, value, source) for stamp, value in values))

    def latest_watch_metric(self, device, kind):
        with self.connect() as database:
            return database.execute("SELECT max(stamp) FROM metrics WHERE device=? AND kind=? AND source='watch'",
                                    (device, kind)).fetchone()[0]

    def import_huawei(self, device, metrics, sleep, workouts, tracks, samples):
        with self.connect() as database:
            database.executemany(
                "INSERT OR IGNORE INTO metrics VALUES (?, ?, ?, ?, ?, 'huawei_export')",
                ((device, stamp, local_day(stamp), kind, value) for (stamp, kind), value in metrics.items()))
            database.executemany("""
                INSERT INTO samples VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)
                ON CONFLICT(device, stamp) DO UPDATE SET
                    steps=coalesce(samples.steps, excluded.steps),
                    calories=coalesce(samples.calories, excluded.calories),
                    distance=coalesce(samples.distance, excluded.distance)
                """, ((device, stamp, local_day(stamp), *row) for stamp, row in samples.items()))
            database.executemany("""
                INSERT INTO sleep SELECT ?, ?, ?, ? WHERE NOT EXISTS (
                    SELECT 1 FROM sleep WHERE device=? AND start < ? AND json_extract(record, '$.end') > ?
                )
                """, ((device, row["start"], local_day(row["end"]), json.dumps(dict(row, imported=True)),
                       device, row["end"], row["start"])
                      for row in sleep))
            database.executemany("""
                INSERT INTO workouts VALUES (?, ?, ?, ?)
                ON CONFLICT(device, start) DO UPDATE SET record=json_patch(excluded.record, workouts.record)
                """, ((device, start, local_day(start), json.dumps(row)) for start, row in workouts.items()))
            database.executemany("INSERT OR IGNORE INTO routes VALUES (?, ?, ?)",
                                 ((device, start, json.dumps(track)) for start, track in tracks.items()))
            database.executemany("""
                UPDATE workouts SET record=json_set(record, '$.hasRoute', json('true'))
                WHERE device=? AND start=?
                """, ((device, start) for start in tracks))

    def snapshot(self, device):
        today = date.today()
        with self.connect() as database:
            days = self.daily_rows(database, device, (today - timedelta(days=365)).isoformat())
            sleep = [json.loads(row[0]) for row in database.execute(
                "SELECT record FROM sleep WHERE device=? ORDER BY start DESC LIMIT 90", (device,))]
            workouts = [json.loads(row[0]) for row in database.execute(
                "SELECT record FROM workouts WHERE device=? ORDER BY start DESC LIMIT 90", (device,))]
        return {"today": today.isoformat(), "days": days, "sleep": sleep, "workouts": workouts}

    def daily_rows(self, database, device, since=""):
        days = {}

        def entry(day):
            return days.setdefault(day, {"day": day})

        for day, steps, calories, distance, heart_rate, oxygen in database.execute("""
            SELECT day, sum(steps), sum(calories), sum(distance), avg(heart_rate), avg(oxygen)
            FROM samples WHERE device=? AND day>=? GROUP BY day
            """, (device, since)):
            row = entry(day)
            if any(value is not None for value in (steps, calories, distance)):
                row.update(steps=steps, calories=calories, distance=distance, activitySource="minute_samples")
            row.update(heartRate=heart_rate, oxygen=oxygen)
        for day, steps, calories, distance in database.execute("""
            SELECT day, steps, calories, distance FROM activity WHERE device=? AND day>=?
            """, (device, since)):
            row = entry(day)
            combined = "activitySource" in row and any(
                value is None and row.get(field) is not None
                for field, value in zip(ACTIVITY_FIELDS, (steps, calories, distance))
            )
            row["activitySource"] = "watch_totals_and_samples" if combined else "watch_totals"
            for field, value in zip(ACTIVITY_FIELDS, (steps, calories, distance)):
                if value is not None:
                    row[field] = value
        for day, minutes in database.execute("""
            SELECT day, sum(json_extract(record, '$.minutes')) FROM sleep
            WHERE device=? AND day>=? GROUP BY day
            """, (device, since)):
            entry(day)["sleepMinutes"] = minutes
        for day, kind, value in database.execute("""
            SELECT day, kind, avg(value) FROM metrics WHERE device=? AND day>=? GROUP BY day, kind
            """, (device, since)):
            row = entry(day)
            if row.get(kind) is None:
                row[kind] = value
        for day, minutes in database.execute("""
            SELECT day, sum(json_extract(record, '$.seconds')) / 60.0 FROM workouts
            WHERE device=? AND day>=? GROUP BY day
            """, (device, since)):
            entry(day)["workoutMinutes"] = minutes
        return [days[day] for day in sorted(days)]

    def export(self, device, directory):
        directory.mkdir(parents=True, exist_ok=True)
        label = f"Watch GT 4 {datetime.now():%Y-%m-%d %H%M%S}"
        with TemporaryDirectory(prefix=".watch-export-", dir=directory) as staging, self.connect() as database:
            folder = Path(staging)
            daily = self.daily_rows(database, device)
            write_csv(folder / "daily-activity.csv",
                      ("date", "steps", "active_kcal", "distance_m", "source"),
                      ((day["day"], *(day.get(key) for key in ACTIVITY_FIELDS), day["activitySource"])
                       for day in daily if "activitySource" in day))
            health = database.execute("""
                SELECT stamp, heart_rate, oxygen FROM samples WHERE device=?
                AND (heart_rate IS NOT NULL OR oxygen IS NOT NULL) ORDER BY stamp
                """, (device,))
            write_csv(folder / "health-readings.csv", ("timestamp", "heart_rate_bpm", "oxygen_percent"),
                      ((timestamp(stamp), hr, oxygen) for stamp, hr, oxygen in health))
            metrics = database.execute("""
                SELECT stamp, kind, value, source FROM metrics WHERE device=? ORDER BY stamp, kind
                """, (device,))
            write_csv(folder / "extended-health.csv", ("timestamp", "metric", "value", "source"),
                      ((timestamp(stamp), kind, value, source) for stamp, kind, value, source in metrics))
            sleep = (json.loads(row[0]) for row in database.execute(
                "SELECT record FROM sleep WHERE device=? ORDER BY start", (device,)))
            write_csv(folder / "sleep.csv",
                      ("start", "end", "asleep_minutes", "score", *(stage + "_minutes" for stage in SLEEP_STAGES)),
                      ((timestamp(row["start"]), timestamp(row["end"]), row["minutes"], row.get("score"),
                        *(row.get("stages", {}).get(stage) for stage in SLEEP_STAGES)) for row in sleep))
            workouts = (json.loads(row[0]) for row in database.execute(
                "SELECT record FROM workouts WHERE device=? ORDER BY start", (device,)))
            write_csv(folder / "workouts.csv",
                      ("start", "end", *(column for _, column in WORKOUT_COLUMNS)),
                      ((timestamp(row["start"]), timestamp(row["end"]), *(row.get(field) for field, _ in WORKOUT_COLUMNS))
                       for row in workouts))
            target = directory / label
            version = 2
            while target.exists():
                target = directory / f"{label} ({version})"
                version += 1
            folder.rename(target)
        return target


def write_csv(path, header, data):
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", newline="", encoding="utf-8") as file:
        csv.writer(file).writerow(header)
        csv.writer(file).writerows(data)
