# Mesh Bridge: design (draft for threat model)

Mesh Bridge sends what an openHop repeater hears to services outside the mesh. It never
transmits. Plugin id `meshbridge`, repo `texasmesh/openhop-meshbridge-plugin`, made from
`openhop-plugin-starter`. It shares code with Mesh Lens and Channel Archive through
**meshkit**, a library vendored (copied, pinned) into each plugin's wheel.

## 1.0 features

1. **Event webhooks** to Discord, Slack or a generic JSON webhook (Matrix hookshot,
   Mattermost):
   - new node heard;
   - repeater gone silent (a repeater not heard for N hours);
   - new hop-hash collision.
2. **Channel relay**: messages on chosen **hashtag** channels, posted to a chosen webhook as
   `[#channel] sender: text`.
3. **Home Assistant** via MQTT discovery. Sensors for the repeater: rx count, forwarded
   count, uptime, noise floor and neighbour count. Optional binary sensors for chosen
   nodes ("heard in the last hour").

## Data in (openHop 1.1.5, API token as in Mesh Lens: `X-API-Key`, loopback only)

- `GET /api/adverts_by_contact_type`: for new-node, silence and collision events.
- `GET /api/stats`: for the HA sensors (bare object, no envelope).
- `GET /api/filtered_packets?type=5&start_timestamp=<last seen>&limit=1000`: group-text
  packets (payload type 5) with `payload` hex, `packet_hash`, `timestamp`, `is_duplicate`,
  path fields. Polled every 15 s. Deduplicated by `packet_hash`. Decrypted with
  `key = sha256("#name")[:16]` (MeshCore hashtag channels; Public uses MeshCore's fixed key, B20) via meshkit, which uses
  openhop-core's `CryptoUtils.mac_then_decrypt`.
- No WebSocket: openHop's /ws/packets takes the token in a URL query parameter.

## Data out

- Webhooks: HTTPS POST, 10 s timeout, no redirects, a bounded queue, a per-target hourly cap.
  Discord `allowed_mentions: {parse: []}`; Slack `&<>` escaped. Text comes from the mesh, so it
  is attacker-controlled (as in OpenBot 2.5.0's webhook sender, which meshkit takes over).
- MQTT: to the operator's broker (host, port, optional TLS, username and password), with discovery
  topics `homeassistant/sensor/meshbridge_<id>/<key>/config`, state topics under
  `meshbridge/<node>/…`, and retained availability. The MQTT client library is `paho-mqtt`
  (a pip dependency).

## Secrets

- The openHop API token: as Mesh Lens (R2-R5, R11: a 0600 file, Connect, Disconnect, Reconnect,
  orphan revoke).
- Webhook URLs (they carry their own credential) and the MQTT password. Proposal: kept in a
  0600 `secrets.json` in the data dir, set through `_cmd` only. config.json holds only
  references by name.

## Rules and limits (proposal)

- Channel relay: hashtag channels only, chosen explicitly. Per-target cap 30 per hour and a
  queue of 100. The text is truncated to 400 chars and the sender to 32 (sanitized as in
  Mesh Lens R7).
- New-node events are batched (one post every 5 minutes at most), because anyone can create
  keypairs.

## Open questions for the threat model

1. Relaying mesh text into Discord/Slack: what else besides mentions and Slack escaping
   (markdown link spoofing, invite links, spam floods by fresh keypairs)?
2. Secrets at rest: is a 0600 secrets.json with `_cmd`-only writes right, given
   same-user plugins and that openHop shows any admin the plugin config?
3. MQTT: TLS by default? Broker allowlist? HA discovery payloads with mesh-sourced names
   (topic injection, HA entity names)?
4. Polling packets with an admin token every 15 s: rate and exposure, and anything about
   `filtered_packets` we should constrain.
5. (Since 1.3.1 the page and README no longer ask the operator to announce the bridge; see B23.)
   Anything about relaying people's channel messages off-mesh (they didn't consent to
   Discord): what notice or limits are owed?

---

## Revision 1: threat-model requirements (accepted in full; these override the draft)

Mesh Lens R2-R12 apply to the token, which has its own file and the name
`Mesh Bridge plugin (meshbridge) <date>`. New here:

**Relayed text** (via meshkit):
- **B1** `relay_text`: newlines and tabs become a space, whitespace collapsed, R7 stripping, then truncation.
- **B2** Discord:
  - escape markdown (``\ * _ ~ ` | > [ ] ( ) # -``);
  - send `allowed_mentions: {parse: []}`. Since 1.2.0 (meshkit 0.3) the post is one embed and no `content`, so mesh text is never unfurled and `flags: 4` isn't needed (it would hide the embed). The embed holds only what the plain line says (B22), never a url, image, thumbnail or icon; author and footer are plain text on Discord and are cleaned, not escaped (`meshbridge/look.py`);
  - a fixed `username`, never taken from mesh data.
- **B3** Slack: escape `&<>` and send `unfurl_links: false, unfurl_media: false`.
- **B4** Generic: a zero-width joiner after every `@`, and the raw fields `channel`, `sender` and `text` sent as well.
- **B5** URLs are defanged by default (`://` becomes `[:]//`). Setting `relay_links` (default false).
- **B6** A webhook's format must match its host: discord → discord.com/discordapp.com `/api/webhooks/`; slack → hooks.slack.com.

**Floods:**
- **B7** Separate budgets per target: relay 30/hour, events 10/hour. A relay flood never blocks events. One "relay paused, N dropped" line per hour.
- **B8** At most 5 messages per sender name per 10 minutes.
- **B9** Silence alerts only for an operator-chosen watchlist of repeater pubkeys. New-node and collision events are batched every 5 minutes, ≤ 20 per batch, then "+N more".
- **B10** Honour `429`/`Retry-After` (≤ 60 s), with one retry per item at most.

**Authenticity:**
- **B11**:
  - relay only `is_duplicate=0`;
  - dedupe by `packet_hash` for 24 h (≤ 10k hashes);
  - drop a message whose plaintext timestamp is more than 15 minutes from when openHop received it;
  - require valid UTF-8, a plain `txt_type`, and the `name: text` shape.
- **B12** Sender names are documented as "as typed on the mesh", unverified.

**Secrets:**
- **B13** `<data>/secrets.json`: dir 0700, file 0600, atomic, `O_NOFOLLOW`.
  - Set only through `_cmd set_secret {kind, name, value}` (B6 validation), which returns `{name, host}`. The page shows name, host and the last 4 characters.
  - config.json holds only references by name. R2a hand-over: the page re-saves config without `_cmd` once the result arrives.
  - `secret_in_config` is flagged if a hooks.slack.com, discord.com/api/webhooks or password-looking value appears in config.json.
- **B14** Logs, errors and runtime identify webhooks by name and host only. The MQTT password is never echoed. paho's logger runs at WARNING with no payload logging.

**MQTT / Home Assistant:**
- **B15** Topics and `unique_id`/`object_id` use only fixed strings plus `[0-9a-f]` pubkey prefixes.
- **B16** Mesh data appears only in `name` (sanitised) and plain state values. Discovery payloads are fixed templates built with `json.dumps`. No `*_template` field ever holds mesh data.
- **B17** The client subscribes only to `homeassistant/status` (to republish on birth). Removing a sensor publishes an empty retained config.
- **B18** `paho-mqtt>=2.1,<3`, imported only when MQTT is enabled.
- TLS is on by default and always verified, with an optional CA file and no "insecure" switch. Plain MQTT is allowed only to loopback, RFC1918/ULA or `.local` hosts, and a password over plain MQTT shows a warning.

**Packets:**
- **B19** The token allowlist adds `/api/filtered_packets` with `type=5` always set, `limit=200`, and float `start_timestamp`/`end_timestamp`.
  - It uses meshkit's `iter_group_text`: pages backwards, ≤ 5 pages per poll, the cursor set to the newest timestamp fully covered, and a "gap" problem if the paging is cut short.
  - Only `payload`, `packet_hash`, `timestamp` and `is_duplicate` are held in memory, plus `hops` (since 1.3.0): the length of `original_path` for flood-routed copies (`route` 0 or 1; none is 0, other routes or a malformed path are unknown). The path itself is dropped as the row arrives. No text is stored.

**People being relayed:**
- **B20** Relay is off by default. Each hashtag channel is opted in by name, and so is Public (the exact name `Public`, using MeshCore's fixed published key; added in 1.1.0, off unless added). There's no raw-key field, so private channels are never relayed, and DMs are never fetched.
- **B21** Messages containing `#nobridge` (configurable) are skipped, and there's an operator blocklist of sender names.
- **B22** Only `[#channel] sender: text` is relayed, plus the hop count (since 1.3.0: the Discord footer and a generic `hops` field; the plain line is unchanged). No SNR, path or repeater hashes, location or pubkey. Accepted: "direct" and small counts hint where a sender is (in range of this repeater); the README says so.
- **B23** The README and page say the plugin can't recall what reaches Discord or Slack. (Since 1.3.1 they no longer tell the operator to announce the bridge or warn about relaying Public: that is the operator's call, not the plugin's.)

Accepted as inherent:
- hashtag channels are readable by name, and Public by anyone (its key is published);
- senders can't be authenticated;
- same-user plugins can read secrets and the token;
- the token has no scope;
- third parties retain relayed text;
- an admin can point a generic webhook at an internal host.

## Contracts (1.0)

meshkit 0.1.0 is vendored at `meshbridge/_vendor/meshkit` (import as `from ._vendor.meshkit import ...`).
Its API: openhop-meshkit/README.md. Token handling follows Mesh Lens exactly, and its
service and token code is the reference: /Users/zfouts/Development/openhop-meshlens-plugin/meshlens/service.py.

**config.json** (no secrets, ever)
```json
{"schema_version": 1, "openhop_url": "http://127.0.0.1:8000", "poll_seconds": 15,
 "event_target": null,
 "events": {"new_node": false, "silence": false, "collision": false},
 "silence_hours": 6, "watchlist": [],
 "relay": {"channels": [], "nobridge_marker": "#nobridge", "blocked_senders": [], "relay_links": false},
 "mqtt": {"enabled": false, "host": "", "port": 8883, "tls": true, "username": "", "ca_file": "",
          "base_topic": "meshbridge", "discovery_prefix": "homeassistant", "sensors_every_s": 60}}
```
- `poll_seconds` 10-120; `silence_hours` 1-168.
- `watchlist`: up to 50 pubkeys (64 hex).
- `relay.channels`: up to 20 `{"channel": "#name", "target": "<webhook name>"}`. The channel matches `^#[A-Za-z0-9_-]{1,31}$` or is exactly `Public` (B20, MeshCore's fixed key), and the target names a configured webhook.
- `event_target`: the name of the webhook events go to, or null.
- `blocked_senders`: up to 200, compared case-insensitively.
- `mqtt.port` 1-65535; `mqtt.ca_file` is a path or "".
- Plain MQTT (`tls: false`) is allowed only to loopback, RFC1918/ULA or `.local` hosts; otherwise it's a problem and MQTT is disabled.

**`<data>/secrets.json`** (0600, set only by `_cmd`)
`{"webhooks": {"<name>": {"url", "format"}}, "mqtt_password": "..."|null}`.

**`_cmd` actions**

| action | args | result |
|---|---|---|
| `connect` / `disconnect` / `refresh` | as Mesh Lens | as Mesh Lens |
| `set_webhook` | `name` (1-32, `[A-Za-z0-9 _-]`), `url`, `format` ∈ discord/slack/generic | `{"name", "host", "last4"}` (B6 check) |
| `delete_webhook` | `name` | `{"deleted": true}` (refused while relay or event_target uses it) |
| `test_webhook` | `name` | `{"queued": true}` (an event-budget post saying "Mesh Bridge test") |
| `set_mqtt_password` / `clear_mqtt_password` | `password` (1-200) / none | `{"set": true}` / `{"cleared": true}` |
| `test_mqtt` | none | `{"connected": bool, "error": str|null}` |

**runtime.json**
```json
{"version": "", "updated_at": 0, "problems": [], "manager": {},
 "connection": {"state": "disconnected", "token_id": null, "error": null, "last_poll": null,
                "next_poll": null, "token_in_config": false, "secret_in_config": false},
 "webhooks": [{"name", "host", "format", "last4", "relay": {"sent": 0, "dropped": 0},
               "event": {"sent": 0, "dropped": 0}, "last_ok": null, "last_error": null, "last_error_at": null}],
 "relay": {"channels": [{"channel", "target", "relayed": 0, "skipped_optout": 0, "skipped_blocked": 0,
                         "skipped_rate": 0, "last_at": null}], "gap": false},
 "events": {"pending_new": 0, "last_batch_at": null,
            "silent": [{"pubkey", "name", "last_seen"}], "collisions_known": 0},
 "mqtt": {"state": "off|connecting|connected|error", "error": null, "last_publish": null},
 "mailbox": {"processed": [], "results": {}}}
```
Mailbox results are capped by size and age, as in Mesh Lens.
