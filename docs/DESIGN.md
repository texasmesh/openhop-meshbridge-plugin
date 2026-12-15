# Mesh Bridge: design (draft for threat model)

Mesh Bridge sends what an openHop repeater hears to services outside the mesh. It never
transmits. Plugin id `meshbridge`, repo `zfouts/openhop-meshbridge-plugin`, made from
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
  `key = sha256("#name")[:16]` (MeshCore hashtag channels) via meshkit, which uses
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
5. Anything about relaying people's channel messages off-mesh (they didn't consent to
   Discord): what notice or limits are owed?
