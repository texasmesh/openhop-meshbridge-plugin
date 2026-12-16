# Licenses and attribution

Mesh Bridge is free software under the [MIT License](../LICENSE).
Copyright (c) 2026 openhop-meshbridge-plugin contributors.

The plugin page shows the same information on its **About** tab, from
[`about/about.toml`](../about/about.toml).

## Data and services

Mesh Bridge reads its data from openHop on this repeater and sends it only to
the places you set up. Each has its own terms.

| Service | Used for | License and terms |
|---|---|---|
| [Discord](https://discord.com/) webhooks | Posting relayed messages and events to a Discord channel (optional; you add the webhook) | [Discord's Terms of Service](https://discord.com/terms) |
| [Slack](https://slack.com/) incoming webhooks | Posting relayed messages and events to a Slack channel (optional; you add the webhook) | [Slack's Terms of Service](https://slack.com/terms-of-service) |
| Your own webhook receiver | Relayed messages and events as JSON (optional; any HTTPS address you add) | Its operator's terms |
| Your MQTT broker ([Home Assistant](https://www.home-assistant.io/)) | Repeater sensors and watched nodes in Home Assistant, by MQTT discovery (optional, off by default) | Its operator's terms |

## What leaves the repeater

Nothing is sent anywhere unless a feature that needs it is in use. No
telemetry.

| To | What is sent | When |
|---|---|---|
| openHop on this repeater (`127.0.0.1:8000` by default; loopback only) | `GET /api/filtered_packets` (group-text packets), `/api/adverts_by_contact_type` (the last 30 days, one request per node type) and `/api/stats`, with the API token in `X-API-Key` and User-Agent `meshkit/<version>`. Stays on this machine. | Packets every `poll_seconds` (default 15) while a channel is opted in; adverts every 2 minutes while events or MQTT watched nodes are on; stats every `sensors_every_s` while MQTT is on, every 2 minutes when nothing else is fetched (to check the token), and once to test a new token |
| openHop's plugin manager on this repeater (local socket `plugin-manager.sock`) | A status request for Mesh Bridge itself. Stays on this machine. | Every 30 seconds |
| The webhook a channel relays to (Discord, Slack or your own) | A POST of one line per message: `[#channel] sender: text` (text up to 400 characters, links defanged unless **Relay links** is on). Discord also gets the name `Mesh Bridge`; a generic webhook gets JSON with `text`, `event`, `source` (`Mesh Bridge`), `channel`, `sender` and `message`. No position, signal, path or pubkey. User-Agent `meshkit/<version>`. | For channels you opt in only. Skipped: messages containing the opt-out marker (`#nobridge` by default), blocked senders, and over 5 per sender in 10 minutes. At most 30 an hour per webhook. |
| The webhook chosen for events | A POST of event batches: new nodes (name, type, first 8 hex of the pubkey), new hop-hash collisions (the prefix, and up to 5 names with pubkey prefixes), and silent watched repeaters (name, pubkey prefix, how long unheard). A generic webhook also gets `event` and `source`. | Only for the event types you turn on: batched at most every 5 minutes per type (20 lines), silent alerts once per silence. At most 10 an hour per webhook. |
| Any configured webhook | The text `Mesh Bridge test`, and a one-line notice when an hourly limit is reached (`Mesh Bridge: Relay paused for this hour, N dropped`) | When you press **Send test** on a webhook; the notice at most once an hour per webhook |
| Your MQTT broker | A connection (TLS by default) with your username and password if set and a random client id; Home Assistant discovery configs and states for packets received, packets forwarded, uptime, noise floor and neighbour count; for each watched node, its name, the first 12 hex of its pubkey and heard `ON` or `OFF`; `online` and `offline` (retained, with a last will). It subscribes only to the discovery prefix's `status` topic. | Only while MQTT is on: sensors every `sensors_every_s` (default 60), watched nodes every 2 minutes; and one connection when you test it from the page |

Nothing else; no telemetry. The page loads nothing from other sites. A webhook
address carries its own secret, so Mesh Bridge never logs it or puts it in
an error message.

## Software

Mesh Bridge runs on these libraries (installed by openHop's plugin manager):

| Package | License | Notes |
|---|---|---|
| [openhop-core](https://github.com/openhop-dev/openhop-core) | MIT | MeshCore channel crypto, used by meshkit |
| [paho-mqtt](https://github.com/eclipse-paho/paho.mqtt.python) | EPL-2.0 OR BSD-3-Clause | MQTT client; loaded only when MQTT is on |
| [PyNaCl](https://github.com/pyca/pynacl) | Apache-2.0 | Used by openhop-core |
| [cffi](https://github.com/python-cffi/cffi) | MIT-0 | Used by PyNaCl |
| [pycparser](https://github.com/eliben/pycparser) | BSD-3-Clause | Used by cffi |
| [PyCryptodome](https://www.pycryptodome.org/) | BSD-2-Clause AND Unlicense AND MIT | Used by openhop-core |
| [PyYAML](https://pyyaml.org/) | MIT | Used by openhop-core |

It also ships meshkit (MIT),
vendored in `meshbridge/_vendor/meshkit/` (version and source commit in
`VENDORED.json`): channel decryption, text sanitising, the openHop API client
and the webhook sender.

The full list, with versions and licenses, is in the SBOM (`sbom.cdx.json`,
CycloneDX) attached to each [release](https://github.com/texasmesh/openhop-meshbridge-plugin/releases)
and summarised on the About tab.

Mesh Bridge reads [MeshCore](https://github.com/meshcore-dev/MeshCore)
packets and adverts (MeshCore is MIT licensed) through openHop and runs as a
plugin of openHop Repeater ([openhop-dev](https://github.com/openhop-dev)).

## Fonts

The page and panel titles use [Michroma](https://github.com/googlefonts/Michroma-font)
(`ui/fonts/Michroma-Regular.ttf`), Copyright 2011 The Michroma Project
Authors, under the [SIL Open Font License 1.1](../ui/fonts/OFL.txt). The page
loads no web fonts or scripts from other sites.

## Icon

The Mesh Bridge icon (`ui/icon.png`) was generated programmatically for this
project (a stdlib PNG script), with no third-party assets. It is part of this
project, under its license.

## Acknowledgements

- The [MeshCore](https://github.com/meshcore-dev/MeshCore) protocol (MIT),
  whose hashtag channels and Public channel Mesh Bridge decrypts (through
  openhop-core) and whose adverts it reads.
- [openHop Repeater](https://github.com/openhop-dev), whose API Mesh Bridge
  reads. Mesh Bridge is one of its plugins.
- [OpenBot](https://github.com/texasmesh/openhop-openbot-plugin), whose channel
  decryption and webhook sender meshkit ported, so Mesh Bridge runs on them.
- [openhop-plugin-starter](https://github.com/texasmesh/openhop-plugin-starter),
  the template Mesh Bridge was made from.

## Disclaimer

Mesh Bridge is open-source software under the MIT license, provided as is,
with no warranty, and we aren't responsible for what happens when you run it.
We test it and run it ourselves, but we're human: mistakes happen, and any
software can have bugs or security holes nobody has found yet.

openHop plugins aren't sandboxed. They run with your repeater's full
permissions, so do your own checks before you install anything. If you install
plugins from a catalogue, whoever controls it decides what your repeater
installs, so only use one run by someone you trust.

We're not affiliated with or endorsed by the openHop project.
