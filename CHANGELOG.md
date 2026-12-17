# Changelog

## Unreleased

### Changed

- New logo and icon, cut out on a transparent background so they sit on
  light and dark pages alike.

## 1.4.2

Repository moved to github.com/texasmesh; links updated. No functional change.

## 1.4.1

Docs only; the plugin itself is unchanged.

- The user guide moved from the README to `docs/USING.md`. `docs/site.json` publishes it, with the licenses and data page, as this plugin's wiki on [openbot.party](https://openbot.party/plugins/meshbridge/), pinned to this release.
- CI checks `docs/site.json` and the pages it lists (`scripts/check_site_docs.py`).

## 1.4.0

- **Sortable tables.** Click a column heading to sort by it, and again to reverse; on a phone, use the **Sort by** menu above the table. The order stays while the page refreshes. Mesh Bridge's tables are the ones on the About tab.

## 1.3.1

- New logo and icon, provided by the project owner.
- Catalogue category is now `integration` (was the template's `utility`).
- The Channel relay tab and README no longer tell you to announce the bridge on each channel, and the Public channel no longer carries a warning. The page still says that posted messages can't be recalled and that sender names aren't verified.

## 1.3.0

- **Hop count on relayed messages.** Discord's footer now shows how many hops the message took to reach your repeater (`📡 #bot · 3 hops · Mesh Bridge`, or `direct`), and generic webhooks get a `hops` field (null when unknown). It's the length of the path openHop recorded for the first copy heard. Only the number is kept: the path is dropped as the row arrives, and no repeater hashes are ever relayed. The plain `[#channel] sender: text` line, and so Slack, is unchanged.

## 1.2.0

- **Discord posts are rich embeds.** Relayed messages show the sender on top, the message as the body and the channel in the footer, with a colour per channel (Public is always blurple). New nodes, hop-hash collisions and silent repeaters are colour-coded cards with one entry per node, and the webhook test is a "connected" card. Mentions still never ping, markdown is still escaped, and the embed never carries a URL, image or icon, so mesh text can't make Discord fetch or preview anything. Slack and generic webhooks are unchanged.
- meshkit 0.3.0 vendored, up from 0.1.0 (adds optional Discord embeds; 0.2.0 added packet-header helpers that Mesh Bridge does not use yet).

## 1.1.0

- **Public can be relayed.** Add `Public` on the Channel relay tab (type `Public`; `#public` is a different, hashtag channel) and its messages are posted as `[Public] sender: text`, with the same filters, opt-out marker, blocklist and rate limit as hashtag channels. Public uses MeshCore's fixed, published key. It is off unless you add it, and the page warns that nobody on Public chose to be bridged. Private channels and direct messages are still never read.

## 1.0.0

First release of Mesh Bridge.

- **Channel relay:** messages on opted-in hashtag channels are posted to a webhook as `[#channel] sender: text`. Private channels, Public and direct messages are never read. A `#nobridge` marker and a sender blocklist opt people out; links are defanged unless you turn on `relay_links`; at most 5 messages per sender name per 10 minutes.
- **Webhooks:** Discord, Slack and generic. Addresses are checked against their format, kept in a private `secrets.json` and never shown again (name, host and last 4 characters only). Separate hourly budgets per webhook, 30 relayed and 10 events, so a flood can't hide alerts. `Retry-After` is honoured up to 60 seconds, with one retry.
- **Events:** batched new-node and hop-hash-collision posts, and silence alerts for a watchlist of up to 50 repeaters.
- **Home Assistant:** MQTT discovery for repeater sensors and a "heard in the last hour" sensor per watchlist node. TLS is on by default and always verified; plain MQTT only to local addresses.
- **openHop token:** created from the page as `Mesh Bridge plugin (meshbridge) <date>`, kept in a `0600` file, used on three read-only endpoints. Disconnect, Reconnect and leftover-token revocation as in Mesh Lens.
- **Known limitation:** after a restart, a node removed from the watchlist can leave a stale sensor in Home Assistant; delete it there.
- Docs: README rewritten; `docs/CONTRACT.md` (the template's) removed, since `docs/DESIGN.md` is the contract.
