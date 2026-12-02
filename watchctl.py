"""Session-bus client for the Watch GT 4 plugin."""

import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

from watch_history import WatchHistory

NAME = "org.kobo.WatchGT4"
PATH = "/org/kobo/WatchGT4"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "kobo-watch-gt4"


def enter_account():
    if not sys.stdin.isatty():
        print("Open this command in a terminal to enter the account ID privately.", file=sys.stderr)
        return 1
    print("Enter the numeric userId of the Huawei account already on this watch.")
    print("Find it using the Huawei/Honor pairing guide linked in the watch panel.")
    print("Press Ctrl+C to cancel.")
    while True:
        account = getpass("Huawei account ID: ").strip()
        if re.fullmatch(r"[0-9]{17,18}", account):
            break
        print("Enter the original 17- or 18-digit account ID.")
    state = STATE_DIR
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with NamedTemporaryFile(dir=state, mode="w", encoding="ascii", delete=False) as file:
        prompt = Path(file.name)
        try:
            file.write(account)
            file.flush()
            prompt.replace(state / "account.pending")
        finally:
            prompt.unlink(missing_ok=True)
    print("ID submitted. Check the Watch GT 4 panel and the watch screen for the result.")
    input("Press Enter to close this window.")
    return 0


def history_command(action, value):
    try:
        if action == "strava-connect":
            from watch_strava import connect
            connect(STATE_DIR)
            print("Strava connected. Use strava-upload to share a workout.")
            return 0

        state_path = STATE_DIR / "companion.json"
        with state_path.open() as stream:
            state = json.load(stream)
        device = state.get("address")
        if not isinstance(device, str) or not device:
            raise ValueError("Set up a Watch GT 4 companion first")
        archive = WatchHistory(STATE_DIR / "history.sqlite3")
        if action == "import-huawei":
            from watch_import import parse_export
            metrics, sleep, workouts, tracks, samples, skipped_files = parse_export(value)
            archive.import_huawei(device, metrics, sleep, workouts, tracks, samples)
            try:
                bus = dbus.SessionBus()
                proxy = dbus.Interface(bus.get_object(NAME, PATH, introspect=False), NAME)
                proxy.RefreshArchive(timeout=2)
            except dbus.DBusException:
                pass
            print(f"Processed {len(workouts)} workouts, {len(tracks)} routes, {len(sleep)} sleep sessions, "
                  f"{len(metrics)} health readings, and {len(samples)} activity samples.")
            if skipped_files:
                print(f"Skipped {skipped_files} unreadable export files.", file=sys.stderr)
        else:
            from watch_strava import upload
            start = int(value)
            workout = archive.workout(device, start)
            if workout is None:
                raise ValueError("No workout found with that start timestamp")
            result = upload(STATE_DIR, workout, archive.route(device, start), status_only=action == "strava-status")
            if result.get("activity_id"):
                print(f"Strava activity {result['activity_id']} is ready.")
            elif result.get("error"):
                print("Strava rejected the upload. Check the Strava website for details.", file=sys.stderr)
                return 1
            else:
                print("Strava is processing the workout. Use strava-status with the same workout start.")
    except FileNotFoundError:
        print("The selected export or the local watch companion setup could not be found.", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, BadZipFile, sqlite3.Error, RecursionError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "power", "watch", "pair", "sync", "test", "notifications-on",
                                           "notifications-off", "finish-setup", "export", "route", "route-gpx",
                                           "import-huawei", "strava-connect", "strava-upload", "strava-status"))
    parser.add_argument("value", nargs="?", help="Huawei export path or workout start (Unix seconds)")
    args = parser.parse_args()
    if args.action in ("route", "route-gpx", "strava-upload", "strava-status"):
        try:
            start = int(args.value or "")
            if not 0 < start <= 0xffffffff:
                raise ValueError
        except ValueError:
            parser.error("Enter the workout start as Unix seconds")
    if args.action == "import-huawei" and not args.value:
        parser.error("Enter the path to a Huawei Health export")
    if args.action == "import-huawei" or args.action.startswith("strava-"):
        return history_command(args.action, args.value)
    if args.action == "finish-setup":
        try:
            return enter_account()
        except (EOFError, KeyboardInterrupt):
            return 0
        except OSError as error:
            print(f"The ID could not be submitted: {error}", file=sys.stderr)
            input("Press Enter to close this window.")
            return 1
    DBusGMainLoop(set_as_default=True)
    try:
        bus = dbus.SessionBus()
        proxy = dbus.Interface(bus.get_object(NAME, PATH, introspect=False), NAME)
        if args.action == "watch":
            def show(snapshot):
                print(snapshot, flush=True)
            bus.add_signal_receiver(show, signal_name="Changed", dbus_interface=NAME, path=PATH, bus_name=NAME)
            show(proxy.Status(timeout=2))
            GLib.MainLoop().run()
        elif args.action == "status":
            print(proxy.Status(timeout=2))
        elif args.action == "power":
            print(proxy.Power(timeout=2))
        elif args.action.startswith("notifications-"):
            proxy.Notifications(dbus.Boolean(args.action.endswith("-on")), timeout=2)
        elif args.action in ("route", "route-gpx"):
            proxy.Route(dbus.Int64(start), dbus.Boolean(args.action == "route-gpx"), timeout=2)
        else:
            methods = {"pair": "Pair", "sync": "Sync", "test": "TestNotification", "export": "Export"}
            proxy.get_dbus_method(methods[args.action])(timeout=2)
    except dbus.DBusException as error:
        print(error.get_dbus_message(), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
