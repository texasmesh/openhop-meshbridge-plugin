"""Names and limits. See docs/DESIGN.md (Revision 1 and Contracts 1.0)."""

import re

PLUGIN_ID = "meshbridge"          # must equal openhop-plugin.json "id"
DISPLAY_NAME = "Mesh Bridge"

CONFIG_POLL_S = 2.0
RUNTIME_HEARTBEAT_S = 5.0
CMD_MAX_AGE_S, CMD_MAX_FUTURE_S = 600.0, 120.0
MAILBOX_RESULTS_KEPT, MAILBOX_PROCESSED_KEPT = 50, 200
CMD_ID_RE = re.compile(r"^c-([0-9]{13})-[a-z0-9]{1,16}$")
# runtime.json is rewritten every heartbeat (SD cards on a Pi): keep mailbox results small
# and short-lived. The page reads a result within seconds of it appearing.
MAILBOX_RESULTS_MAX_BYTES = 512 * 1024
MAILBOX_RESULT_TTL_S = 300.0
MANAGER_CHECK_S = 30.0

# ---- openHop and the token (Mesh Lens R2-R12) ----
DEFAULT_OPENHOP_URL = "http://127.0.0.1:8000"
TOKEN_NAME_PREFIX = "Mesh Bridge plugin (meshbridge)"     # R11: "<prefix> <date>"
STATS_PATH = "/api/stats"
ADVERTS_PATH = "/api/adverts_by_contact_type"
FILTERED_PACKETS_PATH = "/api/filtered_packets"
ALLOWED_GET_PATHS = (STATS_PATH, ADVERTS_PATH, FILTERED_PACKETS_PATH)   # B19, exactly
CONTACT_TYPES = ("Repeater", "Chat Node", "Room Server", "Sensor")
UNREACHABLE_BACKOFF_S = 60.0                              # doubles, capped at 10 minutes
UNREACHABLE_BACKOFF_MAX_S = 600.0
REFRESH_MIN_S = 10.0
ERROR_MAX = 120

# ---- config.json ----
POLL_SECONDS_DEFAULT, POLL_SECONDS_RANGE = 15, (10, 120)
SILENCE_HOURS_DEFAULT, SILENCE_HOURS_RANGE = 6, (1, 168)
WATCHLIST_MAX = 50
RELAY_CHANNELS_MAX = 20
# B20: the Public channel, opted in by this exact name. Its key is MeshCore's fixed,
# published one (MeshCore's docs/companion_protocol.md), not derived from the name.
PUBLIC_CHANNEL = "Public"
PUBLIC_SECRET = bytes.fromhex("8b3387e9c5cdea6ac9e5edbaa115cd72")
BLOCKED_SENDERS_MAX = 200
NOBRIDGE_DEFAULT, NOBRIDGE_MAX = "#nobridge", 32
MQTT_PORT_DEFAULT = 8883
SENSORS_EVERY_S_DEFAULT, SENSORS_EVERY_S_RANGE = 60, (10, 3600)
MQTT_HOST_MAX, MQTT_USERNAME_MAX, CA_FILE_MAX = 253, 100, 1024
TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{1,32}(/[A-Za-z0-9_-]{1,32}){0,3}")   # use fullmatch
PUBKEY_RE = re.compile(r"[0-9a-f]{64}")                                     # use fullmatch

# ---- secrets.json (B13) ----
SECRETS_FILE = "secrets.json"
SECRETS_FILE_MAX_BYTES = 64 * 1024
WEBHOOK_NAME_RE = re.compile(r"[A-Za-z0-9 _-]{1,32}")                       # use fullmatch
WEBHOOK_FORMATS = ("discord", "slack", "generic")
WEBHOOKS_MAX = 20
MQTT_PASSWORD_MAX = 200

# ---- relay (B1-B11, B19-B22) ----
PACKETS_LIMIT, PACKETS_MAX_PAGES = 200, 5
DEDUPE_TTL_S, DEDUPE_MAX = 86400.0, 10_000
CLOCK_SKEW_MAX_S = 900.0                                  # B11: 15 minutes
SENDER_LIMIT, SENDER_WINDOW_S = 5, 600.0                  # B8
SENDERS_TRACKED_MAX = 5000
RELAY_TEXT_MAX = 400
GAP_PROBLEM_S = 3600.0                                    # how long a paging gap is reported

# ---- webhooks (B2-B7, B10) ----
WEBHOOK_USERNAME = "Mesh Bridge"                          # B2: fixed, never mesh data
WEBHOOK_CAPS = {"relay": 30, "event": 10}                 # B7: per target, per hour
WEBHOOK_QUEUE_MAX = 100

# ---- events (B9) ----
ADVERTS_EVERY_S = 120.0
ADVERTS_HOURS = 720                                       # 30 days: the collision window
BATCH_EVERY_S, BATCH_MAX = 300.0, 20
assert BATCH_MAX <= 25  # one Discord embed field per item (look.event_embed); 25 is Discord's cap
PENDING_NEW_MAX = 1000                                    # held; beyond, only counted
EVENTS_STATE_FILE = "events_state.json"
WATCH_HEARD_S = 3600.0                                    # "heard in the last hour"
COLLISION_WINDOW_DAYS, COLLISION_ACTIVE_DAYS, COLLISION_GROUPS_MAX = 30, 7, 200
NAME_MAX = 32

# ---- MQTT (B15-B18) ----
MQTT_CONNECT_TIMEOUT_S = 10.0
MQTT_KEEPALIVE_S = 60
MQTT_BACKOFF_S, MQTT_BACKOFF_MAX_S = 5.0, 300.0
