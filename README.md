# SpoTracker

## How to Configure SpoTracker to Run at Startup

Follow these steps to set up SpoTracker so that it runs automatically when your computer starts:

---

### Steps for Configuration on Windows:
1. **Install the .exe from GitHub Releases:**
   - Windows Defender may exclude the file due to suspected virus (the code is here, everyone can check it)

2. **Run the Installer:**
   - Follow the steps as a normal program

---

### First-Time Execution
- The first time you start your PC, you might be prompted with a dialog asking for confirmation to execute the script.  
  Select **"Don't ask again"** and click **Yes** to allow the script to run automatically.

---

### Data stored
- All the stored data can be found on `C:\Users\your-user\Documents\SpoTracker`

---

### Verifying the Script is Running
- It should show an icon on your hidden tray (Bottom-Right Corner).

---

### Additional Notes
- You can stop SpoTracker by right-clicking on the icon and selecting "Exit".


## Arch Linux / CachyOS / Ryoku (Arch and CachyOS editions)

Install the source package from this repository (run as your normal user):
```sh
sudo pacman -S --needed base-devel git
git clone https://github.com/matchalattewithbanana/spoTracker.git
cd spoTracker
makepkg -si
systemctl --user enable --now spotracker.service
```
The service uses Spotify's MPRIS interface via playerctl and works without a tray on Wayland.
Use `spotracker --settings` for history import or `spotracker --generate-report` for stats. Ryoku editions using Fedora or Void are not supported by this PKGBUILD.
Check tracking with `journalctl --user -u spotracker.service -f`.
Uninstall with `systemctl --user disable --now spotracker.service` and `sudo pacman -R spotracker-git`.
Your local data stays in Documents/SpoTracker.

## Lifetime history

Import Spotify extended-history ZIP, individual JSON, or a directory of JSON files.
Tempo's exported backup ZIP (data.json) and JSON are supported. Existing records are reconciled using the existing title/time matching window; a CSV backup is created before changes.
```sh
spotracker --import ~/Downloads/SpotifyHistory.zip
spotracker --import ~/Downloads/TempoBackup.zip
spotracker --generate-report
```
Reports retain the legacy whole-second CSV format and local timestamps. Imported history is not automatically sent to Tempo.

## Tempo connection (Linux)

Run `spotracker --tempo-pair` in a terminal on the same trusted LAN as your phone.
Scan the QR using Tempo's Desktop Link screen. This implements its v3 ECDH pairing
callback and signed, compressed AES-GCM HTTP /api/plays protocol. New native Spotify
plays of at least five seconds are queued locally and uploaded every five minutes while paired. Acknowledged
batches are removed; errors retain the queue. `spotracker --tempo-status` shows queued
plays; `spotracker --tempo-sync` requests a batch; `spotracker --tempo-unpair`
removes the pairing and unsent queue (not local listening history).
Tempo currently accepts one active desktop pairing, so pairing SpoTracker can replace
your extension pairing. Phone-to-desktop history is available via backup import, not live reverse sync.
No Spotify Web API requests are required for local tracking, import or Tempo sync.


### Everyday commands (Linux)

After installing, run **`spotracker`** to start the service and open the local dashboard at http://127.0.0.1:47815/overview.html. Reports are rebuilt only when history, settings, date or version changes. Visible pages check once per minute; idle Overview and Stats pages refresh automatically, while interactive pages offer a refresh button. Background tabs do not poll. The dashboard uses the existing saved Spotify session.
`spotracker settings` opens settings and imports; `spotracker pair` connects Tempo.
Use `spotracker status`, `spotracker doctor`, `spotracker start`, `spotracker stop`,
`spotracker logs` or `spotracker autostart` without remembering systemctl syntax.
`spotracker update` fetches the latest source into a temporary directory, builds the
Arch package as your normal user, asks Pacman for installation approval, and restarts
an already-running service. It does not edit your existing source checkout or data.
If upgrading from the first Linux package, run `git pull && makepkg -si` once,
then `systemctl --user daemon-reload && systemctl --user restart spotracker.service`.
The report API listens only on loopback and now starts with the Linux background service.
If Spotify's login window cannot open, run `spotracker restart` in your graphical
session and ensure Chromium, Chrome, Brave or Edge is installed.


### Phone playback through KDE Connect

KDE Connect sessions are now discovered alongside native Spotify. Only one playing source is selected at a time. Remote plays are recorded locally, never forwarded back into Tempo. Enable or disable KDE Connect, identifiable Spotify web playback, and optional other MPRIS sources in Settings. Some KDE Connect players omit the original app identity; this means other music-like phone sessions may also be recorded when KDE Connect tracking is enabled. Browser playback without a Spotify URL is only picked up when other players are enabled.

The local Overview displays the current source, observed listening duration and last saved record. Use `spotracker doctor` to inspect all detected players and the actual tracker state. Brief missing metadata pauses observation for up to eight seconds rather than immediately splitting a play. New records are saved when the song changes, repeats, disconnects or the service stops. Tempo backup import retains its existing overlap reconciliation.

Package tests use temporary loopback ports and isolated data directories, so `spotracker update` can run while the installed tracker continues listening. The normal dashboard remains on port 47815.


### Pairing and diagnosing Tempo

Use `spotracker pair --gui` for a graphical QR or open Settings → Connect phone.
Pairing uses desktop TCP 8766 by default, with a three-minute window; the phone's
Tempo receiver uses TCP 8765. Select a different desktop interface with
`spotracker pair --ip 192.168.1.10` (replace the example with your LAN address).
Only permit inbound pairing traffic from your trusted LAN/phone if the firewall blocks it.
Tempo must be above 20% battery and both devices must be mutually reachable.
`spotracker tempo` now checks the signed phone receiver even with an empty queue and
shows the last successful sync and error. The protocol remains encrypted v3;
pairing SpoTracker can replace the extension's one active Tempo pairing.

Idle tracking polls every three seconds rather than every second; active playback
retains one-second sampling. Source settings reload only after changes. Large JSON
API responses spill to a temporary file instead of duplicating the entire response
in memory; playlist cache writes stream to disk. Query discovery is lazy rather
than launching a second browser immediately after Spotify login.

Use `spotracker now` to inspect playback without opening a browser and `spotracker memory` to inspect systemd's current and peak memory for the tracker and its subprocesses. The largest report now streams daily rows directly to disk instead of constructing a duplicate full report in memory.

Tempo sync now retains queued events when the receiver sends an invalid acknowledgement and reports whether the Android receiver needs updating. The report cache is invalidated only by report settings, history, date or application version, not playback-source switches. Android QR decoding and encrypted response corrections are in the Tempo repository; an updated APK is needed for those fixes.

The Top Artists report uses compact integer identifiers for daily listening totals. Artist names are stored once, dates use day numbers, and unique-track and guest counts remain available for every date range.

The Tracks report now accumulates statistics in a single per-song map and streams its output; valid-play percentages, first played dates, replay gaps and playlist filters are retained. Artist and track names are rendered as text rather than HTML.

If the QR scanner rejects the code, use `spotracker pair --manual` in a private terminal and enter the displayed desktop IP, port and token under Tempo → Desktop Link → Manual entry. Keep the terminal open while connecting. This explicit fallback uses Tempo's existing token-based pairing rather than ECDH; the token is confidential. Prefer QR pairing when it works. Subsequent play batches still use authenticated encrypted transport.

Pairing uses the first available desktop callback port in 8766–8775 by default and always displays the selected port. An explicit `--port` is honored or fails with a diagnostic; a cross-process lock prevents multiple SpoTracker pairing windows. Tempo's phone receiver remains on 8765. If Tempo already displays a paired device, disconnect it in Desktop Link before scanning or entering new desktop details. Pairing is not needed every time you listen; the established phone address and token are saved locally.

For networks that block desktop callbacks, Tempo 5.2.4+ supports direct enrollment. Run `spotracker pair --direct`, enter the private token in Tempo → Desktop Link → Manual entry → Direct connection, tap Connect, then enter the phone IP displayed by Tempo in the terminal. No desktop pairing port, QR, or inbound desktop firewall rule is needed. SpoTracker saves the pairing only after verifying an encrypted response from the phone. Both devices still need a reachable network and Tempo's phone receiver must be listening on 8765.

### Automatic QR pairing (Tempo 5.2.5+)

Run `spotracker pair` and scan the graphical QR in Tempo Desktop Link. SpoTracker discovers the phone via its existing mDNS advertisement, verifies a secret-based challenge without sending the secret to discovery candidates, and then verifies the encrypted receiver before saving the pairing. No desktop callback port, inbound firewall exception, or typed token/IP is necessary on a network allowing device discovery. If multicast discovery is blocked, enter only the phone IP in the QR window. Android's cleartext HTTP policy remains unchanged. The old callback mode is available explicitly with `--callback` for compatible clients, but is not recommended for Tempo Android.
