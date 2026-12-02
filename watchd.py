"""User service for a direct Watch GT 4 companion session."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import html
import json
import logging
import os
from pathlib import Path
import re
import secrets
import socket
import sqlite3
import subprocess
import time

import dbus
import dbus.service
from cryptography.exceptions import InvalidTag
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

from watch_history import WatchHistory
from watch_media import WatchMedia
from watch_protocol import AccountMismatch, AuthenticationLost, BindRequired, CommandRejected, ProtocolError, Watch
from watch_routes import decode_track, preview_track, save_gpx

SERVICE = "org.kobo.WatchGT4"
OBJECT = "/org/kobo/WatchGT4"
PROFILE = "org.bluez.Profile1"
DEVICE = "org.bluez.Device1"
UUID = "82ff3820-8411-400c-b85a-55bdb32cf060"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "kobo-watch-gt4"
STATE_FILE = STATE_DIR / "companion.json"
PENDING_ACCOUNT = STATE_DIR / "account.pending"
NOTIFY_RULE = ("type='method_call',interface='org.freedesktop.Notifications',"
               "member='Notify',path='/org/freedesktop/Notifications'")
EXPECTED_ERRORS = (ProtocolError, OSError, KeyError, ValueError, InvalidTag, TypeError)
BATTERY_INTERVAL = 15 * 60
TOTALS_INTERVAL = 5 * 60
FITNESS_INTERVAL = 30 * 60
ACTIVITY_HISTORY_INTERVAL = 2 * 60 * 60
RECONNECT_MIN = 15
RECONNECT_MAX = 5 * 60


def load_state():
    try:
        if STATE_FILE.stat().st_size <= 4096:
            saved = json.loads(STATE_FILE.read_text())
            if isinstance(saved, dict):
                return saved
    except (OSError, ValueError):
        pass
    return {}


class BluetoothProfile(dbus.service.Object):
    def __init__(self, system, controller):
        super().__init__(system, OBJECT)
        self.controller = controller

    @dbus.service.method(PROFILE, in_signature="oha{sv}")
    def NewConnection(self, device, fd, properties):
        self.controller.accept_connection(str(device), fd.take())

    @dbus.service.method(PROFILE, in_signature="o")
    def RequestDisconnection(self, device):
        if str(device) == self.controller.device_path:
            self.controller.drop_channel()

    @dbus.service.method(PROFILE)
    def Release(self):
        self.controller.drop_channel()


class Companion(dbus.service.Object):
    def __init__(self, session, system):
        self.system = system
        self.session = session
        self.saved = load_state()
        self.device_path = None
        self.device_name = ""
        self.address = ""
        self.paired = False
        self.bluetooth_connected = False
        self.registered = False
        self.allow_bind = False
        self.message = ""
        self.phase = "discover"
        self.setup = "complete" if self.saved.get("account") else "account"
        self.setup_message = ""
        self.readings = {}
        self.archive = WatchHistory(STATE_DIR / "history.sqlite3")
        self.archive_data = None
        self.archive_error = False
        self.backfill_date = None
        self.backfill_retry_at = 0
        self.export_pending = False
        self.export_path = ""
        self.export_error = False
        self.route_pending = None
        self.route_state = None
        self.archive_refresh_pending = False
        self.channel = None
        self.watch = None
        self.media = None
        self.next_media_refresh = 0
        self.task = None
        self.active_operation = ""
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.monitor = None
        self.notification_id = 0
        self.notification_count = 0
        self.notice_queue = deque(maxlen=50)
        self.notification_setting = None
        self.notification_retry_at = 0
        self.reconnect_at = 0
        self.reconnect_delay = RECONNECT_MIN
        self.connection_attempts = 0
        self.battery_observed = float("-inf")
        self.battery_read_at = None
        self.battery_source = None
        self.last_sync = float("-inf")
        self.last_history = float("-inf")
        self.last_activity_history = float("-inf")
        self.activity_history_requested = False
        self.last_notice = ""
        self.last_broadcast = None
        super().__init__(dbus.service.BusName(SERVICE, bus=session, do_not_queue=True), OBJECT)
        self.profile = BluetoothProfile(system, self)
        self.bluez = dbus.Interface(system.get_object("org.bluez", "/", introspect=False),
                                    "org.freedesktop.DBus.ObjectManager")
        self.manager = dbus.Interface(system.get_object("org.bluez", "/org/bluez", introspect=False),
                                      "org.bluez.ProfileManager1")
        system.watch_name_owner("org.bluez", self.bluez_owner)
        GLib.timeout_add_seconds(3, self.tick)
        GLib.timeout_add(350, self.flush_notices)
        GLib.timeout_add(160, self.poll_media)
        if self.saved.get("notifications") is True:
            self.start_monitor()
        if self.saved.get("address"):
            self.submit(self.refresh_archive, self.saved["address"])

    def persist(self):
        STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = STATE_DIR / ("companion." + secrets.token_hex(6))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w") as file:
                json.dump(self.saved, file)
            tmp.replace(STATE_FILE)
        finally:
            tmp.unlink(missing_ok=True)

    def bluez_owner(self, owner):
        self.registered = False
        if not owner:
            self.drop_channel()
        else:
            self.tick()

    def tick(self):
        try:
            if not self.registered:
                options = dbus.Dictionary({"Role": "client", "RequireAuthentication": dbus.Boolean(True)},
                                          signature="sv")
                self.manager.RegisterProfile(dbus.ObjectPath(OBJECT), UUID, options, timeout=2)
                self.registered = True
            objects = self.bluez.GetManagedObjects(timeout=2)
        except dbus.DBusException:
            self.publish()
            return True
        devices = []
        for path, entries in objects.items():
            device = entries.get(DEVICE, {})
            name = str(device.get("Name", ""))
            if re.match(r"^HUAWEI WATCH GT\s*4(?:-|\s|$)", name, re.IGNORECASE):
                devices.append((str(path), name, device))
        devices.sort(key=lambda item: (item[2].get("Address") == self.saved.get("address"),
                                       bool(item[2].get("Paired")), bool(item[2].get("Connected"))),
                     reverse=True)
        if devices:
            path, self.device_name, properties = devices[0]
            if self.device_path != path:
                self.drop_channel()
                self.device_path = path
                self.phase, self.message = "pair", ""
                self.readings = {}
                self.battery_observed = float("-inf")
                self.battery_read_at = self.battery_source = None
                self.last_sync = self.last_history = self.last_activity_history = float("-inf")
                self.reconnect_at = 0
                self.reconnect_delay = RECONNECT_MIN
            self.address = str(properties["Address"])
            self.paired = bool(properties.get("Paired"))
            self.bluetooth_connected = bool(properties.get("Connected"))
        else:
            if self.device_path is not None:
                self.drop_channel()
            self.device_path = None
            self.paired = False
            self.bluetooth_connected = False
            self.phase = "discover"
        if not self.is_busy():
            now = time.monotonic()
            battery_due = now - self.battery_observed >= BATTERY_INTERVAL
            if self.export_pending:
                self.export_pending = False
                self.submit(self.export_archive, self.saved["address"])
            elif self.route_pending:
                start, export = self.route_pending
                self.route_pending = None
                self.submit(self.load_route, self.saved["address"], start, export, quiet=True)
            elif self.archive_refresh_pending:
                self.archive_refresh_pending = False
                self.submit(self.refresh_archive, self.saved["address"], quiet=True)
            elif self.phase == "ready" and PENDING_ACCOUNT.is_file():
                try:
                    with PENDING_ACCOUNT.open(encoding="ascii", errors="replace") as prompt:
                        account = prompt.read(64).strip()
                    PENDING_ACCOUNT.unlink()
                except OSError:
                    return True
                if re.fullmatch(r"[0-9]{17,18}", account):
                    self.setup = "checking"
                    self.setup_message = ""
                    self.submit(self.finish_setup, account)
            elif self.phase == "ready" and self.apply_notification_setting():
                pass
            elif (self.phase == "ready" and not self.can_deliver_notice()
                  and now - self.last_history >= FITNESS_INTERVAL):
                self.submit(self.sync_watch, True, battery_due)
            elif (self.phase == "ready" and not self.can_deliver_notice()
                  and now - self.last_sync >= TOTALS_INTERVAL):
                self.submit(self.sync_watch, False, battery_due)
            elif self.phase == "ready" and not self.can_deliver_notice() and battery_due:
                self.submit(self.poll_battery)
            elif (self.phase == "ready" and not self.can_deliver_notice()
                  and (self.activity_history_requested or now - self.last_activity_history >= ACTIVITY_HISTORY_INTERVAL)):
                self.activity_history_requested = False
                self.last_activity_history = now
                self.submit(self.sync_activity_history)
            elif (self.phase == "ready" and not self.can_deliver_notice()
                  and self.backfill_date != date.today() and now >= self.backfill_retry_at):
                self.backfill_retry_at = now + 60
                self.submit(self.backfill_fitness)
            elif (self.phase in ("pair", "offline") and self.paired and self.can_reconnect()
                  and now >= self.reconnect_at):
                self.connect_channel(False)
        self.publish()
        return True

    def can_reconnect(self):
        return self.address == self.saved.get("address") and bool(self.saved.get("token"))

    def is_busy(self):
        return self.task is not None or self.phase in ("connecting", "authenticating", "confirm")

    def connect_channel(self, bind):
        if self.is_busy() or not self.paired or not self.device_path or not self.registered:
            return
        self.allow_bind = bind
        self.reconnect_at = time.monotonic() + self.reconnect_delay
        self.reconnect_delay = min(self.reconnect_delay * 2, RECONNECT_MAX)
        self.connection_attempts += 1
        self.phase, self.message = "connecting", ""
        self.publish()
        device = self.system.get_object("org.bluez", self.device_path, introspect=False)
        device.ConnectProfile(UUID, dbus_interface=DEVICE, timeout=12,
                              reply_handler=lambda: None, error_handler=self.connect_failure)

    def connect_failure(self, error):
        if self.phase == "connecting":
            self.phase = "offline"
            self.message = "Bluetooth companion channel is unavailable"
            self.publish()

    def accept_connection(self, device, descriptor):
        connection = socket.socket(fileno=descriptor)
        if self.device_path != device or self.channel is not None or self.phase != "connecting":
            connection.close()
            return
        self.channel = connection
        self.phase = "authenticating"
        address = self.address
        bind = self.allow_bind
        self.allow_bind = False
        if self.saved.get("address") != address:
            self.stop_monitor()
            self.notice_queue.clear()
            self.archive_data = None
            self.archive_error = False
            self.backfill_date = None
            self.backfill_retry_at = 0
            self.export_path = ""
            self.export_error = False
            self.export_pending = False
            self.saved = {"address": address, "identity": secrets.token_hex(16).upper()}
            self.persist()
        self.submit(self.authenticate, connection, bind)

    def authenticate(self, connection, bind):
        watch = Watch(connection)
        watch.battery_event = lambda percent: self.observe_battery(watch, percent, "watch event")
        identity = self.saved["identity"].encode("ascii")
        token = bytes.fromhex(self.saved["token"]) if self.saved.get("token") else None

        def save(value):
            self.saved["token"] = value.hex()
            self.persist()

        watch.authenticate(identity, token, allow_bind=bind, save_token=save,
                           before_confirmation=lambda: GLib.idle_add(self.confirmation))
        self.watch = watch
        if self.saved.get("account"):
            try:
                watch.finish_setup(self.saved["account"], self.device_name)
            except AuthenticationLost:
                raise
            except AccountMismatch:
                self.saved.pop("account", None)
                self.persist()
                raise
            except (ProtocolError, TimeoutError):
                # The activity and battery paths can still work through this session.
                pass
        self.poll_battery()

    def finish_setup(self, account):
        self.watch.finish_setup(account, self.device_name)
        self.saved["account"] = account
        self.persist()

    def confirmation(self):
        if self.channel is not None:
            self.phase = "confirm"
            self.publish()
        return False

    def drop_channel(self):
        if self.channel is not None:
            try:
                self.channel.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.channel.close()
            self.channel = None
        self.watch = None
        self.media = None
        self.next_media_refresh = 0
        self.allow_bind = False
        self.notification_setting = None
        self.notification_retry_at = 0
        if self.phase != "discover":
            self.phase = "offline"
        self.publish()

    def poll_battery(self):
        watch = self.watch
        if watch is None:
            raise OSError("Watch companion channel is closed")
        self.observe_battery(watch, watch.battery(), "query")

    def observe_battery(self, watch, percent, source):
        GLib.idle_add(self.update_battery, watch, percent, source, time.monotonic(), int(time.time()))

    def update_battery(self, watch, percent, source, observed, wall_time):
        if watch is self.watch and observed >= self.battery_observed:
            self.battery_observed = observed
            self.battery_read_at = wall_time
            self.battery_source = source
            self.readings["battery"] = percent
            self.publish()
        return False

    def poll_media(self):
        if self.phase != "ready" or self.is_busy() or self.watch is None:
            return True
        watch = self.watch
        if watch.can_read():
            self.submit(watch.read_events, quiet=True)
        elif self.setup != "complete":
            return True
        elif self.media is None:
            self.media = WatchMedia(watch)
            watch.media_event = self.media.handle
            self.submit(self.start_media, self.media)
        elif time.monotonic() >= self.next_media_refresh and (self.media.supported or self.media.opened):
            self.next_media_refresh = time.monotonic() + 2
            self.submit(self.media.refresh, quiet=True)
        return True

    def start_media(self, media):
        media.initialize()
        media.refresh()

    def sync_watch(self, history, refresh_battery=False):
        result = {}
        watch = self.watch
        if watch is None:
            raise OSError("Watch companion channel is closed")
        if refresh_battery:
            self.poll_battery()
        device = self.saved["address"]
        totals = {}
        try:
            totals = watch.totals()
            result.update(totals)
        except AuthenticationLost:
            raise
        except (TimeoutError, ProtocolError):
            pass
        stamp = int(time.time())
        samples = ()
        if history:
            try:
                samples = watch.fitness_samples(date.today())
                for minute, readings in samples:
                    for field in ("heartRate", "oxygen"):
                        if field in readings:
                            result.update({field: readings[field], field + "Time": minute})
            except AuthenticationLost:
                raise
            except (TimeoutError, ProtocolError):
                pass
        if totals or samples:
            result.update(self.refresh_archive(device, self.archive.save_fitness, stamp, totals, samples))
        result["syncedAt"] = stamp
        return result

    def refresh_archive(self, device, save=None, *data):
        try:
            if save:
                save(device, *data)
            return {"archive": self.archive.snapshot(device), "archiveError": False}
        except (sqlite3.Error, OSError) as error:
            logging.warning("Local health history is unavailable: %s", error)
            return {"archiveError": True}

    def backfill_fitness(self):
        watch = self.watch
        if watch is None:
            raise OSError("Watch companion channel is closed")
        device = self.saved["address"]
        today = date.today()
        try:
            day = self.archive.next_backfill_day(device, today)
        except (sqlite3.Error, OSError) as error:
            logging.warning("Could not read the local archive: %s", error)
            return {"archiveError": True, "backfillComplete": today}
        if day is None:
            return {"backfillComplete": today}
        samples = watch.fitness_samples(day)
        return self.refresh_archive(device, self.archive.save_fitness, int(time.time()), {}, samples, day.isoformat())

    def sync_activity_history(self):
        watch = self.watch
        if watch is None:
            raise OSError("Watch companion channel is closed")
        result = {}
        for key, read in (("sleepHistory", watch.sleep_history), ("workoutHistory", watch.workout_history)):
            try:
                result[key] = read()
                result[key + "Error"] = False
            except AuthenticationLost:
                raise
            except (TimeoutError, ProtocolError) as error:
                logging.warning("Could not sync %s: %s", key, error)
                result[key + "Error"] = True
        if "sleepHistory" in result:
            latest = next(iter(result["sleepHistory"]), None)
            result["sleepMinutes"] = (latest["minutes"] if latest and time.time() - latest["end"] <= 36 * 3600
                                      else None)
        if "sleepHistory" in result or "workoutHistory" in result:
            result["historySyncedAt"] = int(time.time())
        try:
            stress = watch.stress_history()
            if stress:
                self.archive.save_metrics(self.saved["address"], "stress", stress, "watch")
            result["stressHistoryError"] = False
        except AuthenticationLost:
            raise
        except (TimeoutError, ProtocolError, sqlite3.Error) as error:
            logging.debug("Could not sync watch stress: %s", error)
            result["stressHistoryError"] = True
        try:
            device = self.saved["address"]
            last_temperature = self.archive.latest_watch_metric(device, "skinTemperature")
            temperature = watch.skin_temperature(last_temperature)
            if temperature:
                self.archive.save_metrics(device, "skinTemperature", temperature, "watch")
            result["skinTemperatureSupported"] = watch.dictionary_available
            result["skinTemperatureError"] = False
        except (TimeoutError, ProtocolError, sqlite3.Error) as error:
            logging.debug("Could not sync watch skin temperature: %s", error)
            result["skinTemperatureError"] = True
        result.update(self.refresh_archive(self.saved["address"], self.archive.save_sessions, result))
        return result

    @staticmethod
    def downloads_directory():
        try:
            downloads = subprocess.run(["xdg-user-dir", "DOWNLOAD"], check=True, capture_output=True,
                                       text=True, timeout=2).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            downloads = ""
        directory = Path(downloads) if downloads else Path.home() / "Downloads"
        if not directory.is_absolute():
            directory = Path.home() / "Downloads"
        return directory

    def load_route(self, device, start, export):
        state = {"start": start, "busy": False}
        try:
            track = self.archive.route(device, start)
            if track is None:
                workout = self.archive.workout(device, start)
                if not workout or not workout.get("hasRoute"):
                    return {"routeState": dict(state, error="routeUnavailable")}
                if self.phase != "ready" or self.watch is None:
                    return {"routeState": dict(state, error="routeConnect")}
                track = decode_track(self.watch.workout_route(workout))
                self.archive.save_route(device, start, track)
            state["points"] = preview_track(track)
            if export:
                state["exportPath"] = str(save_gpx(self.downloads_directory(), start, track))
        except AuthenticationLost:
            raise
        except (OSError, sqlite3.Error, ValueError, ProtocolError):
            state["error"] = "routeExportError" if "points" in state else "routeReadError"
        return {"routeState": state}

    def export_archive(self, device):
        try:
            path = self.archive.export(device, self.downloads_directory())
            return {"exportPath": str(path), "exportError": False}
        except (sqlite3.Error, OSError) as error:
            logging.warning("Could not export the watch history: %s", error)
            return {"exportPath": "", "exportError": True}

    def submit(self, operation, *args, quiet=False):
        if not quiet:
            self.message = ""
        self.task = self.worker.submit(operation, *args)
        name = operation.__name__
        self.active_operation = name
        self.task.add_done_callback(lambda result: GLib.idle_add(self.complete, name, args, result))
        if not quiet:
            self.publish()

    def complete(self, operation, args, task):
        self.task = None
        self.active_operation = ""
        try:
            result = task.result()
        except BindRequired:
            self.drop_channel()
            self.phase = "needs_auth"
        except AccountMismatch as error:
            self.setup = "account"
            self.setup_message = str(error)
            if operation == "authenticate":
                self.drop_channel()
        except EXPECTED_ERRORS as error:
            if operation == "load_route":
                self.route_state = {"start": args[1], "busy": False, "error": "routeConnect"}
            if operation == "send_notice" and isinstance(error, CommandRejected):
                self.remove_notice(args[0])
                self.message = str(error)
            elif operation == "send_notice" or isinstance(error, AuthenticationLost) or operation in ("sync_watch", "poll_battery", "authenticate"):
                self.drop_channel()
                self.message = str(error) if isinstance(error, ProtocolError) else "Reconnecting to the watch"
            elif isinstance(error, OSError) and not isinstance(error, TimeoutError):
                self.drop_channel()
                self.message = "Watch companion channel was interrupted"
            else:
                self.message = str(error) if isinstance(error, ProtocolError) else "Watch did not confirm the last request"
            if operation == "finish_setup":
                self.setup = "account"
                self.setup_message = self.message
            if operation == "backfill_fitness":
                self.backfill_retry_at = time.monotonic() + 180
        else:
            result = result or {}
            if "archive" in result:
                self.archive_data = result.pop("archive")
            if "archiveError" in result:
                self.archive_error = result.pop("archiveError")
            if "backfillComplete" in result:
                self.backfill_date = result.pop("backfillComplete")
            if "routeState" in result:
                self.route_state = result.pop("routeState")
            if operation == "export_archive":
                self.export_path = result.pop("exportPath")
                self.export_error = result.pop("exportError")
            if operation == "send_notice":
                self.remove_notice(args[0])
                self.notification_count += 1
            if self.channel is not None:
                self.readings.update(result)
                if operation == "authenticate":
                    self.reconnect_delay = RECONNECT_MIN
                    self.phase = "ready"
                if operation == "sync_watch":
                    self.last_sync = time.monotonic()
                    if args[0]:
                        self.last_history = self.last_sync
                if operation == "change_notifications":
                    self.notification_setting = args[0]
                if operation == "send_test":
                    self.last_notice = "Test notification sent"
                    self.notification_count += 1
                if operation == "finish_setup":
                    self.setup = "complete"
                    self.setup_message = ""
                if operation == "authenticate":
                    self.apply_notification_setting()
        self.publish()
        return False

    def change_notifications(self, enabled):
        watch = self.watch
        if watch is None:
            raise OSError("Watch companion channel is closed")
        watch.notification_state(enabled)

    def apply_notification_setting(self):
        desired = self.saved.get("notifications")
        now = time.monotonic()
        if desired is None or desired == self.notification_setting or now < self.notification_retry_at:
            return False
        self.notification_retry_at = now + 12
        self.submit(self.change_notifications, desired)
        return True

    def start_monitor(self):
        if self.monitor is not None:
            return
        monitor = dbus.SessionBus(private=True)
        monitor.add_message_filter(self.incoming_notice)
        interface = dbus.Interface(monitor.get_object("org.freedesktop.DBus", "/org/freedesktop/DBus",
                                                      introspect=False), "org.freedesktop.DBus.Monitoring")
        try:
            interface.BecomeMonitor(dbus.Array([NOTIFY_RULE], signature="s"), dbus.UInt32(0), timeout=2)
        except dbus.DBusException:
            monitor.close()
            self.message = "This desktop session does not allow notification monitoring"
            return
        self.monitor = monitor

    def stop_monitor(self):
        if self.monitor is not None:
            self.monitor.close()
            self.monitor = None

    def incoming_notice(self, connection, message):
        if (message.get_member() != "Notify" or message.get_interface() != "org.freedesktop.Notifications"
                or message.get_path() != "/org/freedesktop/Notifications"):
            return
        args = message.get_args_list()
        if len(args) != 8 or self.saved.get("notifications") is not True:
            return
        app, _, _, title, body, _, hints, _ = args
        if hints.get("transient", False) or app in ("Watch GT 4", "kobo.watch-gt4"):
            return

        def plain(value):
            return html.unescape(re.sub(r"<[^>]*>", "", str(value)))[:254]

        self.notice_queue.append(self.new_notice(plain(app), plain(title), plain(body)))
        self.publish()

    def flush_notices(self):
        if self.can_deliver_notice() and not self.is_busy():
            self.submit(self.send_notice, self.notice_queue[0])
        return True

    def can_deliver_notice(self):
        return bool(self.notice_queue) and self.phase == "ready" and self.notification_setting is True

    def remove_notice(self, notice):
        if self.notice_queue and self.notice_queue[0] is notice:
            self.notice_queue.popleft()

    def new_notice(self, app, title, body):
        self.notification_id = (self.notification_id % 65535) + 1
        return (self.notification_id, app, title, body)

    def send_notice(self, notice):
        watch = self.watch
        if watch is None:
            raise OSError("Watch companion channel is closed")
        watch.notification(*notice)

    def send_test(self, notice):
        watch = self.watch
        if watch is None:
            raise OSError("Watch companion channel is closed")
        restore = self.saved.get("notifications") is not True
        if self.notification_setting is not True:
            watch.notification_state(True)
        try:
            watch.notification(*notice)
        finally:
            # Allow the watch time to present the test before restoring its relay setting.
            if restore:
                time.sleep(3)
                try:
                    watch.notification_state(False)
                except (TimeoutError, ProtocolError):
                    pass

    def status(self):
        media = self.media
        return {"name": self.device_name, "phase": self.phase, "bluetoothConnected": self.bluetooth_connected,
                "paired": self.paired, "busy": self.is_busy(), "message": self.message, "readings": self.readings,
                "canReconnect": self.can_reconnect() and self.phase != "needs_auth",
                "notifications": self.saved.get("notifications") is True,
                "notificationMonitor": self.monitor is not None, "notificationsQueued": len(self.notice_queue),
                "forwarding": self.monitor is not None and self.phase == "ready" and self.notification_setting is True,
                "notificationsDelivered": self.notification_count, "notice": self.last_notice,
                "setup": self.setup, "setupMessage": self.setup_message,
                "historyBusy": self.active_operation == "sync_activity_history",
                "archive": self.archive_data, "archiveError": self.archive_error,
                "exportBusy": self.export_pending or self.active_operation == "export_archive",
                "exportPath": self.export_path, "exportError": self.export_error,
                "route": self.route_state,
                "music": {"supported": media.supported or media.opened,
                          "metadataAccepted": media.acknowledged, "remoteOpened": media.opened,
                          "commandsHandled": media.actions, "lastAction": media.last_action}
                if media else None}

    def publish(self):
        snapshot = json.dumps(self.status(), sort_keys=True)
        if snapshot != self.last_broadcast:
            self.last_broadcast = snapshot
            self.Changed(snapshot)

    @dbus.service.method(SERVICE, out_signature="s")
    def Status(self):
        return json.dumps(self.status())

    @dbus.service.method(SERVICE, out_signature="s")
    def Power(self):
        watch = self.watch
        commands = watch.sent_commands.copy() if watch is not None else {}
        return json.dumps({
            "phase": self.phase, "battery": self.readings.get("battery"),
            "batteryReadAt": self.battery_read_at, "batterySource": self.battery_source,
            "connectionAttempts": self.connection_attempts,
            "sentCommands": {f"{service:02x}/{command:02x}": count
                             for (service, command), count in sorted(commands.items())},
        })

    @dbus.service.method(SERVICE)
    def Pair(self):
        if self.phase != "ready":
            self.connect_channel(not self.can_reconnect() or self.phase == "needs_auth")

    @dbus.service.method(SERVICE)
    def Sync(self):
        if not self.is_busy() and self.phase == "ready":
            self.activity_history_requested = True
            self.submit(self.sync_watch, True, True)

    @dbus.service.method(SERVICE)
    def Export(self):
        if self.saved.get("address") and self.active_operation != "export_archive":
            self.export_pending = True
            self.export_path = ""
            self.export_error = False
            self.publish()

    @dbus.service.method(SERVICE, in_signature="xb")
    def Route(self, start, export):
        if self.saved.get("address") and 0 < start <= 0xffffffff and self.active_operation != "load_route":
            self.route_pending = (int(start), bool(export))
            previous = self.route_state or {}
            points = previous.get("points", []) if previous.get("start") == start else []
            self.route_state = {"start": int(start), "busy": True, "points": points}
            self.publish()

    @dbus.service.method(SERVICE)
    def RefreshArchive(self):
        if self.saved.get("address"):
            self.archive_refresh_pending = True

    @dbus.service.method(SERVICE, in_signature="b")
    def Notifications(self, enabled):
        if not self.is_busy() and self.saved.get("token"):
            self.saved["notifications"] = bool(enabled)
            self.persist()
            if enabled:
                self.start_monitor()
            else:
                self.stop_monitor()
                self.notice_queue.clear()
            self.notification_retry_at = 0
            if self.phase == "ready":
                self.apply_notification_setting()
            self.publish()

    @dbus.service.method(SERVICE)
    def TestNotification(self):
        if not self.is_busy() and self.phase == "ready":
            self.last_notice = ""
            notice = self.new_notice("Omarchy", "Hello from Omarchy", "Your Watch GT 4 is connected directly to Linux.")
            self.submit(self.send_test, notice)

    @dbus.service.signal(SERVICE, signature="s")
    def Changed(self, snapshot):
        pass


def main():
    DBusGMainLoop(set_as_default=True)
    service = Companion(dbus.SessionBus(), dbus.SystemBus())
    GLib.MainLoop().run()
    return service


if __name__ == "__main__":
    main()
