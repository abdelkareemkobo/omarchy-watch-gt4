# Watch GT 4 for Omarchy

A Quickshell bar widget and a Linux companion service for the Huawei Watch GT 4. After setup, the watch connects directly to Linux over Bluetooth Classic. Read battery and activity, browse history, forward desktop notifications, and control Linux playback from the watch.

![Watch GT 4 workout details and offline route preview with sample data](preview.png)

## Install

Requires the Omarchy Quickshell shell, BlueZ, systemd, Python, and the `python-dbus`, `python-gobject`, and `python-cryptography` Arch packages. `wireplumber` provides `wpctl` for volume controls. Linux media controls use a compatible MPRIS player.

```sh
omarchy plugin add https://github.com/abdelkareemkobo/omarchy-watch-gt4 --enable
config="${XDG_CONFIG_HOME:-$HOME/.config}"
install -Dm644 "$config/omarchy/plugins/kobo.watch-gt4/systemd/kobo-watch-gt4.service" \
  "$config/systemd/user/kobo-watch-gt4.service"
systemctl --user daemon-reload
systemctl --user enable --now kobo-watch-gt4.service
```

The user service is required for live watch functions. Installing the widget does not install or start that service. Click the watch icon in the bar after pairing through the desktop Bluetooth menu. Follow **Finish pairing** in the panel if the watch needs the numeric user ID of the Huawei account already associated with it. Enter it in the local prompt. Switching companions can require reconnecting the watch to Huawei Health later.

To update, run `omarchy plugin update kobo.watch-gt4` and `systemctl --user restart kobo-watch-gt4.service`.

## Use

| Panel | Features |
| --- | --- |
| Today | Battery, steps, distance, calories, heart rate, recent sleep, and notification controls. |
| Sleep | Sleep sessions, stages, score, and breathing rate when the watch supplied them. |
| Workouts | Summary and workout details. Expand a workout with a route, choose **Load route**, then **Export GPX**. The offline preview draws the track and its endpoints without map tiles. |
| Trends | Up to 365 days of locally saved data, charts, CSV export, and **Import Huawei Health**. Stress, skin temperature, and sleep breathing appear when available. |

Turn on **Desktop notifications** in the panel to forward alerts. Up to 50 recent alerts wait in memory while the watch is disconnected and are sent after it reconnects. To control playback, swipe right from the watch face to **Assistant·TODAY** and use the music card.

The battery indicator accepts Bluetooth updates from the watch and requests a reading after 15 minutes without one. Activity totals sync about every five minutes, and detailed health history syncs less often. **Sync now** requests fresh battery and health readings. For troubleshooting, run `python3 -B "${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/plugins/kobo.watch-gt4/watchctl.py" power`. It shows the last observed charge and counts of commands sent on the current Bluetooth session. Reading the counts does not send traffic to the watch. The counts describe companion activity and cannot measure the watch's energy consumption.

The Watch GT 4 is the tested model. Health and GPS availability depend on the watch firmware, its recorded data, and its advertised protocol capabilities. Direct GPS downloads use the newer Huawei file-transfer service. Downloaded and imported tracks can be viewed and exported later while disconnected.

## Huawei Health history

Choose a Huawei Health data export in **Trends**, or run the CLI below. The importer reads the Huawei Health detail, sample sequence, per-minute activity, and motion path JSON files from a ZIP up to 512 MiB or a selected JSON file. It can import supported workouts and route points, sleep stages, activity samples, heart rate, SpO₂, stress, skin temperature, and breathing fields from compatible exports. Existing watch readings take precedence when they overlap. Export formats outside those JSON records, including the separate SportsHealth Excel summary, are outside this import's coverage.

```sh
watchctl="${XDG_CONFIG_HOME:-$HOME/.config}/omarchy/plugins/kobo.watch-gt4/watchctl.py"
python3 -B "$watchctl" import-huawei "/path/to/Huawei Health.zip"
```

## Strava

Strava is opt-in. Create API credentials under your Strava account, set the callback domain to `127.0.0.1`, and enter the credentials in the terminal. Authorize the app in your browser. The integration uploads one selected GPS workout at a time, with its coordinates, timestamps, and available elevation. Strava applies your account's activity privacy settings. [Strava API settings](https://www.strava.com/settings/api)

```sh
python3 -B "$watchctl" strava-connect
python3 -B "$watchctl" status | jq '.archive.workouts[] | {start, hasRoute}'
python3 -B "$watchctl" strava-upload WORKOUT_START
python3 -B "$watchctl" strava-status WORKOUT_START
```

Use the integer `start` for a workout whose route is already loaded or imported. OAuth tokens and upload receipts are kept locally. You can revoke access through Strava's account settings.

## Data and permissions

The service runs as your user. It uses BlueZ on the system bus, exposes its own session D-Bus interface, and reads MPRIS metadata and controls. With notification forwarding enabled, it monitors calls to the standard desktop notification service. Watch setup, the health database, and optional Strava credentials are stored under `${XDG_STATE_HOME:-~/.local/state}/kobo-watch-gt4`. CSV and GPX exports go to Downloads. The only optional network integration is the explicit Strava workflow. Huawei export import and route rendering run locally.

Keep health archives, exports, and pairing state outside the checkout. Use example data for public screenshots and tests.

## Remove

```sh
systemctl --user disable --now kobo-watch-gt4.service
rm "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/kobo-watch-gt4.service"
systemctl --user daemon-reload
omarchy plugin remove kobo.watch-gt4
```

The local state directory is retained for reinstalling or accessing your existing history. Remove it separately if you want to clear pairing credentials and health history.

## Development

```sh
python3 -B -m unittest discover -s tests -v
omarchy plugin validate "$PWD"
```

Licensed under [AGPL-3.0-or-later](LICENSE). Protocol and export references include [Gadgetbridge](https://codeberg.org/Freeyourgadget/Gadgetbridge) and [JoyoFit's protocol notes](https://github.com/dzulfikar08/joyofit/blob/master/protocol/README.md).
