# Sengled Remote

A tiny, free, open-source way to control Sengled Wi-Fi light bulbs from your
phone's browser — no Sengled account, no cloud, no app store.

## Why this exists

Sengled's cloud is gone: the company folded, its Alexa skill was pulled, and
the Sengled Home app can no longer sign anyone in. But the bulbs themselves
never stopped listening — a Sengled Wi-Fi bulb still accepts simple commands
from anything on the same home network (UDP port 9080). This project is just
a small bridge that speaks that protocol, plus a phone-friendly web page
that talks to the bridge.

## What it does

- Finds your bulbs on the Wi-Fi ("Find my bulbs")
- Per bulb: on/off, brightness, any color, preset color swatches, and a
  warm ↔ cool white-temperature slider
- An "All bulbs" on/off for everything at once
- Bulb names you choose are remembered on the phone

## Requirements

- **Python 3** on any home computer, old laptop, or Raspberry Pi that can be
  left on while you use it. No installs beyond Python itself — the bridge
  uses only the standard library.
- **Bulbs:** Sengled **Wi-Fi** models only — the model code printed on the
  bulb's base starts with **W** (e.g. W21-N13, W11-N13, W31-N15). The bulbs
  must still be joined to your home Wi-Fi. (If a bulb was reset and never
  rejoined, it has to be put back on the Wi-Fi first.)
- **Phone:** any phone browser, on the **same home Wi-Fi** as the bulbs and
  the computer running the bridge.

## Run it

On the home computer:

```
python3 bridge.py
```

It prints the address to open, something like:

```
  Open one of these on your phone (same home Wi-Fi):
    http://192.168.1.50:8787/
```

Open that on your phone, tap **Find my bulbs**, and you're in. On an iPhone
you can use Share → **Add to Home Screen** so it sits on the home screen like
an app.

Stop it any time with Ctrl+C on the computer.

### Options

```
python3 bridge.py --port 9000     # use a different port
python3 bridge.py --selftest      # run the built-in checks and exit
```

## Honest limits

- **Wi-Fi (W) bulbs only.** Zigbee bulbs (code starts with E) and Bluetooth
  bulbs (code starts with B) never join your Wi-Fi, so nothing on the network
  can reach them this way — those still pair directly to a hub or Echo.
- **The bridge has to be running.** If the computer sleeps or the program is
  closed, the page won't load. A Raspberry Pi or an old laptop left plugged
  in works well.
- **No Alexa, no Google Home, no control away from home.** Everything stays
  on your home network, by design — that's also why it keeps working with
  Sengled's servers gone.
- Schedules and away-from-home control aren't included. (Phone Shortcuts
  automations hitting the bridge address can fake simple schedules while
  you're home.)

## How it works

`bridge.py` is a small HTTP server (Python standard library only). It serves
`index.html` and exposes a JSON API:

- `GET /api/discover` — broadcasts `search_devices` to the network and lists
  every bulb that answers
- `POST /api/cmd` — sends one command to one bulb
  (`{ip, func, param}`; func is checked against an allowlist)
- `GET /api/status?ip=...` — asks one bulb who it is and how bright it is

The bulbs speak JSON over UDP port 9080, e.g.
`{"func": "set_device_color", "param": {"red": 255, "green": 0, "blue": 0}}`.

## Phone-only setup (iPhone, a-Shell)

No computer needed: the whole remote also exists as **one file**,
`sengled.py`, with the control page built into it. It runs right on the
iPhone in a free shell app, and the phone talks to the bulbs over the same
Wi-Fi it’s already on.

1. Install **a-Shell** from the App Store (free).
2. Open a-Shell and download the single file from this repo’s raw GitHub
   URL:

   ```
   curl -L -o sengled.py https://raw.githubusercontent.com/nickschumacher1/sengled-remote/main/sengled.py
   ```

   (Or download `sengled.py` in Safari and move it into a-Shell’s folder
   with the Files app.)
3. Run it:

   ```
   python3 sengled.py
   ```

4. If iOS pops up a **local network** permission prompt (“a-Shell would
   like to find and connect to devices on your local network”), tap
   **Allow** — without it the phone can’t reach the bulbs.
5. Leave a-Shell running, open **Safari**, and go to:

   ```
   http://127.0.0.1:8787
   ```

   Tap **Find my bulbs** and you’re in. Share → **Add to Home Screen**
   makes it sit on the home screen like an app.

**If the page stops loading:** iOS puts a-Shell to sleep when it’s been in
the background a while. Just reopen a-Shell and run `python3 sengled.py`
again — your bulb names are saved in the page, so nothing is lost.

## Credit

The bulb protocol used here comes from the open-source
**SengledTools** project — https://github.com/HamzaETTH/SengledTools —
specifically its `UDP_COMMANDS_REFERENCE.md`, worked out by Sengled owners
after the company's cloud went away. This project is an independent,
unofficial tool and is not affiliated with Sengled.
