# openhop-meshbridge-plugin

<p align="center"><img src="docs/logo.png" alt="Mesh Bridge logo" width="360"></p>

**Mesh Bridge** is a plugin for the [openHop](https://openhop.dev) Repeater that sends what your repeater hears to places outside the mesh. It relays messages from hashtag channels you choose (and Public, if you add it), and mesh events such as new nodes, silent repeaters and hop-hash collisions, to Discord, Slack or a generic webhook. It also publishes your repeater's sensors to Home Assistant over MQTT. It is receive-only: it never transmits and runs no companion. It reads packets and adverts that openHop has already stored, through openHop's own HTTP API on the same machine.

It needs openHop Repeater 1.1.4 or newer, and it needs an openHop API token. Read [Connect](docs/USING.md#connect) before you install it: that token is more powerful than Mesh Bridge needs. Mesh Bridge also stores webhook addresses and an MQTT password, and it can post other people's messages to services you can't take them back from. Read [Channel relay](docs/USING.md#channel-relay) before you turn that on.

## Features

- **Channel relay:** messages on hashtag channels you opt in, and optionally Public, posted to a webhook as `[#channel] sender: text`. Off until you choose a channel.
- **Events:** a batched list of new nodes, an alert when a repeater on your watchlist goes silent, and a list of new hop-hash collisions. All off until you turn them on.
- **Home Assistant:** repeater sensors (packets received and forwarded, uptime, noise floor, neighbours) and a "heard in the last hour" sensor per node on your watchlist, through MQTT discovery. Off until you enter a broker.

## Install

Either:

- Install **Mesh Bridge** from the [openCatalog plugin](https://github.com/texasmesh/openhop-opencatalog-plugin), which reads the [texasmesh/opencatalog](https://github.com/texasmesh/opencatalog) catalogue; or
- Download `openhop_meshbridge_plugin-<version>-py3-none-any.whl` from the [Releases page](https://github.com/texasmesh/openhop-meshbridge-plugin/releases) and upload it with **Install** on the repeater's **Plugins** page.

Then enable **Mesh Bridge**, open its page and, on the **Connection** tab, choose **Connect to openHop**. The page has five tabs: Connection, Webhooks, Channel relay, Events and Home Assistant.

## Guide

Setting it up, every setting, and what it stores and sends: [docs/USING.md](docs/USING.md), also at [openbot.party/plugins/meshbridge/guide](https://openbot.party/plugins/meshbridge/guide).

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

Mesh Bridge is built from [openhop-plugin-starter](https://github.com/texasmesh/openhop-plugin-starter).

## Support

If Mesh Bridge is useful to you, you can [buy me a coffee](https://buymeacoffee.com/zfouts).

## License

MIT. See [LICENSE](LICENSE).
Licenses and attribution, outside services and what leaves the repeater: [docs/ATTRIBUTION.md](docs/ATTRIBUTION.md).
