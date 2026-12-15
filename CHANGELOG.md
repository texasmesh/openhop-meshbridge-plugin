# Changelog

## 1.0.0

First release of Mesh Bridge.

- **Channel relay:** messages on opted-in hashtag channels are posted to a webhook as `[#channel] sender: text`. Private channels, Public and direct messages are never read. A `#nobridge` marker and a sender blocklist opt people out; links are defanged unless you turn on `relay_links`; at most 5 messages per sender name per 10 minutes.
- **Webhooks:** Discord, Slack and generic. Addresses are checked against their format, kept in a private `secrets.json` and never shown again (name, host and last 4 characters only). Separate hourly budgets per webhook, 30 relayed and 10 events, so a flood can't hide alerts. `Retry-After` is honoured up to 60 seconds, with one retry.
- **Events:** batched new-node and hop-hash-collision posts, and silence alerts for a watchlist of up to 50 repeaters.
- **Home Assistant:** MQTT discovery for repeater sensors and a "heard in the last hour" sensor per watchlist node. TLS is on by default and always verified; plain MQTT only to local addresses.
- **openHop token:** created from the page as `Mesh Bridge plugin (meshbridge) <date>`, kept in a `0600` file, used on three read-only endpoints. Disconnect, Reconnect and leftover-token revocation as in Mesh Lens.
- **Known limitation:** after a restart, a node removed from the watchlist can leave a stale sensor in Home Assistant; delete it there.
- Docs: README rewritten; `docs/CONTRACT.md` (the template's) removed, since `docs/DESIGN.md` is the contract.
