# openhop-meshbridge-plugin

**Mesh Bridge** is a plugin for the [openHop](https://openhop.dev) Repeater that sends what your repeater hears to places outside the mesh. It relays messages from hashtag channels you choose (and Public, if you add it), and mesh events such as new nodes, silent repeaters and hop-hash collisions, to Discord, Slack or a generic webhook. It also publishes your repeater's sensors to Home Assistant over MQTT. It is receive-only: it never transmits and runs no companion. It reads packets and adverts that openHop has already stored, through openHop's own HTTP API on the same machine.

It needs openHop Repeater 1.1.4 or newer, and it needs an openHop API token. Read [Connect](#connect) before you install it: that token is more powerful than Mesh Bridge needs. Mesh Bridge also stores webhook addresses and an MQTT password, and it can post other people's messages to services you can't take them back from. Read [Channel relay](#channel-relay) before you turn that on.

## Features

- **Channel relay:** messages on hashtag channels you opt in, and optionally Public, posted to a webhook as `[#channel] sender: text`. Off until you choose a channel.
- **Events:** a batched list of new nodes, an alert when a repeater on your watchlist goes silent, and a list of new hop-hash collisions. All off until you turn them on.
- **Home Assistant:** repeater sensors (packets received and forwarded, uptime, noise floor, neighbours) and a "heard in the last hour" sensor per node on your watchlist, through MQTT discovery. Off until you enter a broker.

## Install

Either:

- Install **Mesh Bridge** from the [openCatalog plugin](https://github.com/zfouts/openhop-opencatalog-plugin), which reads the [zfouts/opencatalog](https://github.com/zfouts/opencatalog) catalogue; or
- Download `openhop_meshbridge_plugin-<version>-py3-none-any.whl` from the [Releases page](https://github.com/zfouts/openhop-meshbridge-plugin/releases) and upload it with **Install** on the repeater's **Plugins** page.

Then enable **Mesh Bridge**, open its page and, on the **Connection** tab, choose **Connect to openHop**. The page has five tabs: Connection, Webhooks, Channel relay, Events and Home Assistant.

## Connect

Mesh Bridge gets its data from openHop's API, and that needs an API token. Connecting makes one for you: the page asks openHop to create a token named `Mesh Bridge plugin (meshbridge) <date>` and hands it to the Mesh Bridge service. You must be signed in to openHop as an administrator.

**openHop API tokens can't be limited.** A token has full administrator access, exactly like your own sign-in. It never expires, and a token can create more tokens. Mesh Bridge only reads with it, but the token itself could do anything. Anyone or anything that gets the token controls your repeater.

What Mesh Bridge does to reduce the risk:

- **A private file.** The token is stored only in a file in the plugin's data directory, mode `0600`, written atomically. Mesh Bridge refuses to use it if the file is a symlink, is owned by someone else, or is readable by anyone but its owner. (`meshbridge/_vendor/meshkit/token.py`, used by `meshbridge/service.py`)
- **Never shown or logged.** The token is not kept in `config.json` or `runtime.json`, and it is never displayed, logged or put in an error message. The page handles it only while connecting. If a token-like value ever turns up in the plugin's settings, the page warns you and offers to remove it. (`token_like_in` in `meshkit/token.py`, `ui/js/app.js`)
- **Three read-only endpoints.** The service sends the token only on `GET` requests to `/api/stats`, `/api/adverts_by_contact_type` and `/api/filtered_packets`. Any other path is refused in the code. (`ALLOWED_GET_PATHS` in `meshbridge/constants.py`) Packets are requested only while at least one channel is opted in, and only group-text packets (`type=5`).
- **Only to openHop on this machine.** The `openhop_url` setting must be `http://` to `127.0.0.1`, `::1` or `localhost`. Anything else is rejected and the default `http://127.0.0.1:8000` is used. (`parse_config` in `meshbridge/service.py`)

None of this makes the token or the secrets below safe from other software on the same machine: openHop plugins aren't sandboxed and run as the same operating-system user. Install only plugins you trust.

### Disconnect, Reconnect and leftover tokens

- **Disconnect** revokes the token in openHop first, then deletes Mesh Bridge's copy. If openHop can't revoke it, Mesh Bridge stays connected rather than forget a token that still works. While disconnected, nothing is relayed and no events are sent. Webhooks and settings are kept.
- **Reconnect** creates a new token, gives it to Mesh Bridge, and then revokes the old one. Use it if openHop says the token was rejected (for example, you revoked it) or if the token was exposed.
- **Leftover tokens.** If an earlier install or an interrupted connect left tokens named `Mesh Bridge plugin (meshbridge)...` in openHop, the page lists them under **Leftover tokens** so you can revoke them. Each still has full access until you do.

**Disconnect before uninstalling.** If you uninstall Mesh Bridge while connected, its token stays valid in openHop.

## Webhooks

Add webhooks on the **Webhooks** tab, then point the relay and the events at them by name. You can save up to 20.

| Format | Address must be | What is posted |
|---|---|---|
| Discord | `https://discord.com/api/webhooks/...` (or `discordapp.com`) | A rich embed and no `content` (see **How it looks on Discord** below). Markdown is escaped wherever Discord renders it, and every part is cut to Discord's limits. `allowed_mentions` is set to parse nothing, so `@everyone` and role pings do nothing. The embed never carries a URL, image or icon, and mesh text is never in `content`, so Discord makes no link previews. The username is always "Mesh Bridge", never taken from mesh data |
| Slack | `https://hooks.slack.com/...` | `text` with `&`, `<` and `>` escaped; link and media unfurling off |
| Generic | any `https` address, with no user, password or fragment | JSON with `text`, `event` and `source` (`Mesh Bridge`); a zero-width joiner after every `@` in `text`. Relayed messages also carry the raw fields `channel`, `sender`, `message` and `hops` |

**How it looks on Discord.** Each post is an embed with a coloured bar. (`meshbridge/look.py`)

- **Relayed message:** the sender's name on top, the message as the body, and `📡 #channel · 3 hops · Mesh Bridge` in the footer. Each channel keeps its own colour, so you can tell channels apart at a glance; Public is always blurple.
- **New nodes:** a green card titled `🆕 New nodes heard (N)`, with one tile per node (name, type and key prefix), three to a row.
- **Hop-hash collisions:** an orange card titled `⚠️ New hop-hash collisions (N)`, one entry per prefix with its members.
- **Silent repeater:** a red card titled `🔇 Repeater gone quiet`, with the node's name, key prefix and how long it has been quiet.
- **Test:** a green `✅ Mesh Bridge is connected` card.

Slack and generic webhooks get the same plain text as before.

The address must match its format; the page refuses a Discord address that isn't on Discord. (`check_url` and `build_payload` in `meshbridge/_vendor/meshkit/webhook.py`) Webhooks are sent with a 10-second timeout, no redirects, and only `https`. A generic webhook can point at an internal address on your network, so only an administrator should be able to add one.

**How the address is kept.** A webhook address carries its own credential, so it is treated like the token. It is saved only in `secrets.json` in the plugin's data directory (directory `0700`, file `0600`, written atomically, never through a symlink), and it is set only from the page. After you save it the page shows the webhook's name, its host and the last 4 characters, and never the address again. The address is not kept in `config.json`, and logs, errors and `runtime.json` identify a webhook only by name and host. If a Discord or Slack address ever turns up in `config.json`, the page warns you. To change an address, save the webhook again under the same name. A webhook that is in use can't be deleted until you change what uses it. (`meshbridge/secrets.py`, `_set_webhook` and `_delete_webhook` in `meshbridge/service.py`)

**Budgets.** Each webhook has two separate hourly budgets: **30 relayed messages** and **10 events**. A flood of chat can never use up the budget for your alerts, and the reverse. When a budget runs out, Mesh Bridge posts one line a hour ("Mesh Bridge: Relay paused for this hour, N dropped") and drops the rest. Up to 100 messages wait in a queue; beyond that they are dropped. **Send test** posts "Mesh Bridge test" and counts against the event budget. (`WEBHOOK_CAPS` and `WEBHOOK_QUEUE_MAX` in `meshbridge/constants.py`, `_paused_notice` in `meshbridge/service.py`)

**Retry-After.** If a service answers `429 Too Many Requests` with a `Retry-After` of 60 seconds or less, Mesh Bridge waits that long and tries that one message once more. A longer wait, or any other error, is a failure and the message is not retried. The failure shows under the webhook on the page. (`_retry_after` in `meshkit/webhook.py`)

## Channel relay

The relay reads group-text packets that your repeater has heard, decrypts those on the channels you chose (hashtag channels, and Public if you added it), and posts them to a webhook. The relay is **off** until you add a channel on the **Channel relay** tab, and you can add up to 20, each sent to a webhook you name. A relay you switch on starts from now, not from old messages.

**What is relayed.** Exactly one line per message, `[#channel] sender: text`, plus how many hops the message took to reach your repeater, and nothing else: no signal strength, path, repeater names or hashes, location or public key. The hop count is the length of the path openHop recorded for the first copy heard ("direct" when it came straight from the sender, which tells readers the sender was within radio range of your repeater; small counts likewise hint where someone is), shown in the Discord footer and sent as `hops` to a generic webhook (null when unknown, for example on a direct-routed copy). Slack gets the line alone. The sender is the name typed in the message, cleaned and cut to 32 characters. The text has line breaks and control characters removed, whitespace collapsed, and is cut to 400 characters. (`Relay._one` in `meshbridge/relay.py`)

**What is never relayed.**

- Private channels and direct messages. Only hashtag channels and Public, which you opt in by name, are ever opened: there is no field for a channel key, and direct messages are never fetched. (`meshbridge/relay.py`, `_plan` in `meshbridge/service.py`)
- The Public channel, unless you add it. Type `Public` (not `#public`, which is a separate hashtag channel). Public uses MeshCore's fixed, published key, so anyone can read it. It is also every node's default channel: the people on it didn't choose to be bridged and you can't reach them all to tell them. Relay it only if your community has agreed. (`PUBLIC_CHANNEL` in `meshbridge/constants.py`)
- A message that openHop heard a second time (duplicates), or one already relayed in the last 24 hours.
- A message whose own clock is more than 15 minutes from when openHop received it, one that isn't valid UTF-8, or one without the `name: text` shape.
- A message containing `#nobridge` (see below), or from a blocked sender.
- More than 5 messages from the same sender name in 10 minutes, across all channels.

Nothing about a message is kept: only its packet hash (for 24 hours, at most 10,000) and a count per sender name.

**Opting out.** A message that contains the marker `#nobridge` anywhere, in any capitalisation, is never relayed. You can change the marker (2 to 32 characters, no spaces) on the Channel relay tab. Tell people on the channel about it. You can also list **blocked senders**, one name per line, compared without regard to case. Names aren't verified, so this stops casual noise, not someone determined.

**Links.** Links are defanged by default: `https://example.com` is posted as `https[:]//example.com`, so a chat client doesn't make it clickable. Turn on **Relay links** (`relay_links`) only if you accept that anyone on the mesh can put a clickable link in your Discord or Slack. This also applies to names in sender and node fields.

**Pings and embeds.** On Discord, mentions are switched off, and the only embed is Mesh Bridge's own, so no link previews are made. On Slack, link previews are off and `&`, `<` and `>` are escaped. On a generic webhook, `@` is broken with a zero-width joiner. How a generic receiver renders the text is up to the receiver.

**Anyone can post as any name.** A hashtag channel is a name, and anyone who knows the name can read it and write to it as any sender. Mesh Bridge can't tell who really sent a message; sender names are shown as typed on the mesh and are unverified. Don't treat a relayed line as coming from the person it names.

**Tell people on the channel.** People on a mesh channel didn't agree to have their messages posted on Discord or Slack. Before you turn a channel on, announce on that channel that it is bridged, to which service, and how to opt out. What reaches Discord or Slack **can't be recalled** by Mesh Bridge: those services and anyone reading the channel keep what they received, and deleting a message there does nothing on the mesh. The page repeats this when you add a channel.

## Events

Events go to one webhook, chosen on the **Events** tab, and use its 10-per-hour event budget. Events are fetched from openHop's adverts every 2 minutes, only while a webhook is set and at least one event is on.

- **New nodes.** Nodes whose first-heard time is later than the newest one already seen. Anyone can create new node identities, so they are **batched**: at most one post every 5 minutes, listing up to 20 nodes (`name (type, key prefix)`) and then "+N more". The first check after you install only sets the starting point, and a restart carries on from where it left off, so neither floods you. Names are as advertised and unverified.
- **Silent repeaters.** A **watchlist** of up to 50 repeaters by their 64-character public key, and a number of hours of silence (1 to 168, default 6). Only watchlist nodes are checked; Mesh Bridge doesn't alert on every quiet node. You get one alert when a node passes the limit, and another only after it has been heard and gone quiet again. A key openHop has no advert for in 30 days is reported as "not heard in 30 days". Silence alerts are posted straight away, not batched.
- **Hop-hash collisions.** Repeaters heard in the last 30 days whose public keys start with the same 1, 2 or 3 bytes can't be told apart in a route. Each new group is posted in a batch (5 minutes, up to 20, then "+N more"), with up to 5 members shown. A group that breaks up and later forms again is reported again.

(`meshbridge/events.py`, `meshbridge/analytics.py`)

## Home Assistant

Turn on **Home Assistant** on its tab and enter your broker. Mesh Bridge publishes discovery messages, so the entities appear in Home Assistant by themselves, and republishes them when Home Assistant restarts (it listens to `homeassistant/status` and nothing else). It never sends anything from the broker to the mesh.

**Sensors.** All under one device, "Mesh Bridge repeater", refreshed every 60 seconds by default (10 to 3600):

| Sensor | State topic | Unit |
|---|---|---|
| Packets received | `meshbridge/repeater/rx_count` | counter |
| Packets forwarded | `meshbridge/repeater/forwarded_count` | counter |
| Uptime | `meshbridge/repeater/uptime_seconds` | s |
| Noise floor | `meshbridge/repeater/noise_floor_dbm` | dBm |
| Neighbours | `meshbridge/repeater/neighbours` | count |

For each node on your watchlist there is also a `<name> heard` binary sensor, on when the node was heard in the last hour, at `meshbridge/node/<12 hex digits of its key>/heard`. A sensor appears only when openHop reports its value. Availability is at `meshbridge/status` (`online` or `offline`, retained, with an `offline` last will). Discovery configs go under `homeassistant/sensor/...` and `homeassistant/binary_sensor/...`. You can change `base_topic` and `discovery_prefix` in the plugin's `config.json`; they must differ.

**Transport and password.**

- **TLS is on by default** (port 8883) and is always verified: against the system's certificate authorities, or the file in `ca_file` if you set one. There is no switch to skip verification.
- **Plain MQTT** (TLS off) is allowed only to a local address: `localhost`, a loopback address, `10.x`, `172.16`-`31.x`, `192.168.x`, an IPv6 `fc00::/7` address, or a `.local` name. To anything else, Mesh Bridge refuses and MQTT stays off. If you set a password with TLS off, the page warns you that it is sent unencrypted.
- The MQTT password is stored in `secrets.json` like webhook addresses, set from the page and never shown again. **Test connection** connects once and reports the result.

Only fixed text and your own settings make up topics and IDs. Mesh data appears only as a sensor's name (cleaned) and as plain state values, and discovery payloads contain no templates. (`meshbridge/mqtt.py`)

**Known limitation.** If you remove a node from the watchlist and Mesh Bridge restarts before you do, the node's "heard" sensor can stay in Home Assistant as a stale entity, because the list of what was announced is kept only while the plugin runs. Delete the entity in Home Assistant. Removing a node while Mesh Bridge keeps running clears its sensor properly.

## Privacy and security

- **What leaves the repeater, and where.** Relayed lines and events go to the webhooks you added. Sensor values go to the broker you entered. Nothing else is sent to any outside service, and the page loads no outside resources.
- **What is kept.** Settings in `config.json` (no secrets); the token in its own `0600` file; webhook addresses and the MQTT password in `secrets.json` (`0600`); a small file of event markers (the newest first-heard time, known collision groups and silence alerts already sent). Messages are not stored, and Mesh Bridge keeps no history of what it relayed.
- **Secrets.** The token, webhook addresses and MQTT password are set only through the page, never appear in `config.json`, and are never logged or shown again. The page shows a warning if one appears in settings.
- **Mesh data is hostile.** Names and text come from anyone with a radio. They are cleaned of control and direction-override characters and escaped for each service, but cleaning can't make a message true. Sender names and node names are unverified.
- **Relaying people's messages.** Tell people on each relayed channel. Mesh Bridge can't recall what it has posted. This is the largest risk of the plugin; weigh it before you turn on a channel.
- **Inherent limits.** Hashtag channels are readable by anyone who knows the name, and Public by anyone at all. Other plugins on the same machine can read the token and the secrets. The token has no scope. Discord, Slack and your broker keep what you send them.

## Development

Python 3.10 or newer.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
ruff check .
pytest
```

The design and threat-model notes are in [docs/DESIGN.md](docs/DESIGN.md): Revision 1 (B1 to B23) overrides the draft above it, and its Contracts section gives the config, secrets and command shapes. openHop plugin facts are in [docs/GUIDE.md](docs/GUIDE.md), and [docs/CATALOGUE.md](docs/CATALOGUE.md) covers listing a release in a catalogue. Shared code (channel decryption, text cleaning, the webhook sender) is the **meshkit** library, vendored into `meshbridge/_vendor/meshkit`.

Mesh Bridge is built from [openhop-plugin-starter](https://github.com/zfouts/openhop-plugin-starter).

## License

MIT. See [LICENSE](LICENSE).
Licenses and attribution, outside services and what leaves the repeater: [docs/ATTRIBUTION.md](docs/ATTRIBUTION.md).
