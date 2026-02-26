#!/usr/bin/env python3
from __future__ import annotations
"""
🎾 Padel Monitor Bot v2
Standalone Telegram Bot + Playtomic Availability Monitor
mit interaktiver Filter-Konfiguration pro User.

Starten:  python3 padel_monitor.py
Stoppen:  Ctrl+C

Telegram Commands:
  /start  — Monitoring aktivieren + Filter einrichten
  /stop   — Monitoring deaktivieren
  /filter — Filter neu konfigurieren
  /status — Aktuellen Status anzeigen
  /check  — Sofort freie Plätze prüfen
"""

import json
import logging
import threading
import time
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

# ═══════════════════════════════════════════════════════════════════
# Logging
# ═══════════════════════════════════════════════════════════════════
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("padel_monitor")

# ═══════════════════════════════════════════════════════════════════
# Constants
# ═══════════════════════════════════════════════════════════════════
BASE_DIR = Path(__file__).parent
CONFIG_PATH = BASE_DIR / "telegram_config.json"
SUBSCRIBERS_PATH = BASE_DIR / "subscribers.json"
SNAPSHOT_PATH = BASE_DIR / "monitor_snapshot.json"

PLAYTOMIC_API = "https://api.playtomic.io/v1/availability"
TELEGRAM_API = "https://api.telegram.org/bot{token}"
LOCAL_TZ = ZoneInfo("Europe/Berlin")

WEEKDAYS_DE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
WEEKDAY_FULL_DE = {
    0: "Montag", 1: "Dienstag", 2: "Mittwoch",
    3: "Donnerstag", 4: "Freitag", 5: "Samstag", 6: "Sonntag",
}
WEEKDAY_EN_TO_NUM = {
    "Monday": 0, "Tuesday": 1, "Wednesday": 2,
    "Thursday": 3, "Friday": 4, "Saturday": 5, "Sunday": 6,
}

# Conversation states
STATE_IDLE = "idle"
STATE_AWAITING_EARLIEST = "awaiting_earliest"
STATE_AWAITING_LATEST = "awaiting_latest"
STATE_AWAITING_COURT_TYPE = "awaiting_court_type"

DEFAULT_FILTER = {
    "weekdays": [0, 1, 2, 3, 4, 5, 6],  # alle Tage
    "earliest": "08:00",
    "latest": "22:00",
    "include_indoor": True,
    "include_outdoor": True,
}


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        log.error(f"Config nicht gefunden: {CONFIG_PATH}")
        sys.exit(1)
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


# ═══════════════════════════════════════════════════════════════════
# Subscriber Management (thread-safe)
# ═══════════════════════════════════════════════════════════════════
class SubscriberManager:
    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()
        self._data: dict[str, dict] = {}
        self._load()

    def _load(self):
        if self._path.exists():
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            self._data = raw.get("active", {})
        else:
            self._data = {}

    def _save(self):
        self._path.write_text(
            json.dumps({"active": self._data}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def subscribe(self, chat_id: str, name: str, filter_cfg: dict | None = None) -> bool:
        with self._lock:
            is_new = chat_id not in self._data
            self._data[chat_id] = {
                "name": name,
                "subscribed_at": datetime.now().isoformat(),
                "filter": filter_cfg or DEFAULT_FILTER.copy(),
            }
            self._save()
            if is_new:
                log.info(f"✅ Neuer Subscriber: {name} ({chat_id})")
            return is_new

    def update_filter(self, chat_id: str, filter_cfg: dict):
        with self._lock:
            if chat_id in self._data:
                self._data[chat_id]["filter"] = filter_cfg
                self._save()

    def unsubscribe(self, chat_id: str) -> bool:
        with self._lock:
            if chat_id not in self._data:
                return False
            name = self._data[chat_id].get("name", chat_id)
            del self._data[chat_id]
            self._save()
            log.info(f"🔕 Unsubscribed: {name} ({chat_id})")
            return True

    def is_subscribed(self, chat_id: str) -> bool:
        with self._lock:
            return chat_id in self._data

    def get_filter(self, chat_id: str) -> dict:
        with self._lock:
            sub = self._data.get(chat_id, {})
            return sub.get("filter", DEFAULT_FILTER.copy())

    def get_all(self) -> dict[str, dict]:
        with self._lock:
            return {k: v.copy() for k, v in self._data.items()}

    def count(self) -> int:
        with self._lock:
            return len(self._data)


# ═══════════════════════════════════════════════════════════════════
# Telegram Bot
# ═══════════════════════════════════════════════════════════════════
class TelegramBot:
    def __init__(self, token: str):
        self.token = token
        self.api = TELEGRAM_API.format(token=token)
        self._offset = 0

    def send_message(self, chat_id: str, text: str, reply_markup: dict | None = None) -> bool:
        payload: dict = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "Markdown",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            resp = requests.post(f"{self.api}/sendMessage", json=payload, timeout=10)
            return resp.status_code == 200
        except Exception as e:
            log.warning(f"Send error ({chat_id}): {e}")
            return False

    def answer_callback(self, callback_id: str, text: str = "") -> bool:
        try:
            requests.post(
                f"{self.api}/answerCallbackQuery",
                json={"callback_query_id": callback_id, "text": text},
                timeout=5,
            )
            return True
        except Exception:
            return False

    def edit_message(self, chat_id: str, message_id: int, text: str, reply_markup: dict | None = None) -> bool:
        payload: dict = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "Markdown",
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            resp = requests.post(f"{self.api}/editMessageText", json=payload, timeout=10)
            return resp.status_code == 200
        except Exception:
            return False

    def broadcast(self, text: str, chat_ids: list[str]) -> int:
        ok = 0
        for cid in chat_ids:
            if self.send_message(cid, text):
                ok += 1
        return ok

    def get_updates(self, timeout: int = 10) -> list[dict]:
        try:
            resp = requests.get(
                f"{self.api}/getUpdates",
                params={
                    "offset": self._offset,
                    "timeout": timeout,
                    "allowed_updates": json.dumps(["message", "callback_query"]),
                },
                timeout=timeout + 5,
            )
            if resp.status_code != 200:
                return []
            data = resp.json()
            updates = data.get("result", [])
            if updates:
                self._offset = updates[-1]["update_id"] + 1
            return updates
        except Exception:
            return []


# ═══════════════════════════════════════════════════════════════════
# Playtomic API
# ═══════════════════════════════════════════════════════════════════
def fetch_day(tenant_id: str, date: str) -> list[dict]:
    resp = requests.get(
        PLAYTOMIC_API,
        params={
            "sport_id": "PADEL",
            "tenant_id": tenant_id,
            "start_min": f"{date}T00:00:00",
            "start_max": f"{date}T23:59:59",
        },
        headers={"Accept": "application/json", "User-Agent": "PadelMonitorBot/2.0"},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def query_availability(config: dict) -> list[dict]:
    """Fragt alle freien Plätze ab (ungefiltert, alle Tage)."""
    mon = config["monitor"]
    tenant_id = mon["tenant_id"]
    courts = mon.get("courts", {})
    days_ahead = mon.get("days_ahead", 14)

    # Alle Courts holen — Indoor/Outdoor wird per User gefiltert
    if not courts:
        return []

    allowed_ids = {c["id"] for c in courts.values()}
    id_to_name = {c["id"]: n for n, c in courts.items()}
    id_to_type = {c["id"]: c.get("type", "?") for c in courts.values()}

    today = datetime.now().date()
    dates = [(today + timedelta(days=d)).strftime("%Y-%m-%d") for d in range(days_ahead + 1)]

    rows = []
    for date in dates:
        try:
            raw = fetch_day(tenant_id, date)
        except Exception as e:
            log.warning(f"API-Fehler für {date}: {e}")
            continue
        for resource in raw:
            rid = resource.get("resource_id", "")
            if rid not in allowed_ids:
                continue
            for slot in resource.get("slots", []):
                try:
                    utc_time_str = slot.get("start_time", "")
                    slot_date = resource.get("start_date", date)
                    # UTC → Lokalzeit konvertieren
                    utc_dt = datetime.strptime(f"{slot_date} {utc_time_str}", "%Y-%m-%d %H:%M:%S")
                    utc_dt = utc_dt.replace(tzinfo=timezone.utc)
                    local_dt = utc_dt.astimezone(LOCAL_TZ)
                    local_time_str = local_dt.strftime("%H:%M:%S")
                    local_date_str = local_dt.strftime("%Y-%m-%d")
                except ValueError:
                    continue
                rows.append({
                    "Datum": local_date_str,
                    "Platz": id_to_name.get(rid, rid[:8]),
                    "Typ": id_to_type.get(rid, "?"),
                    "Startzeit": local_time_str,
                    "Dauer": slot.get("duration", 0),
                    "Preis": slot.get("price", "?"),
                })

    rows.sort(key=lambda r: (r["Datum"], r["Startzeit"], r["Platz"]))
    return rows


# ═══════════════════════════════════════════════════════════════════
# Change Detection
# ═══════════════════════════════════════════════════════════════════
def slot_key(row: dict) -> str:
    return f'{row["Datum"]}|{row["Platz"]}|{row["Startzeit"]}|{row["Dauer"]}'


def grouped_slot_key(row: dict) -> str:
    """Key ohne Dauer — für die Gruppierung."""
    return f'{row["Datum"]}|{row["Platz"]}|{row["Startzeit"]}'


class ChangeDetector:
    def __init__(self, path: Path):
        self._path = path
        self._prev_keys: set[str] = set()
        self._prev_rows: list[dict] = []
        self._load()

    def _load(self):
        if self._path.exists():
            data = json.loads(self._path.read_text(encoding="utf-8"))
            self._prev_keys = set(data.get("keys", []))
            self._prev_rows = data.get("rows", [])

    def _save(self, keys: set, rows: list):
        self._path.write_text(
            json.dumps({
                "keys": list(keys),
                "rows": rows,
                "timestamp": datetime.now().isoformat(),
            }, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def check(self, current_rows: list[dict]) -> tuple[list[dict], list[dict], bool]:
        current_keys = {slot_key(r) for r in current_rows}
        is_first = len(self._prev_keys) == 0

        new_keys = current_keys - self._prev_keys
        removed_keys = self._prev_keys - current_keys

        new_slots = [r for r in current_rows if slot_key(r) in new_keys]
        removed_slots = [r for r in self._prev_rows if slot_key(r) in removed_keys]

        self._prev_keys = current_keys
        self._prev_rows = current_rows
        self._save(current_keys, current_rows)

        return new_slots, removed_slots, is_first


# ═══════════════════════════════════════════════════════════════════
# Slot Grouping & Filtering
# ═══════════════════════════════════════════════════════════════════
def group_slots(slots: list[dict]) -> list[dict]:
    """
    Gruppiert Slots nach Datum+Platz+Startzeit.
    Verschiedene Dauern (60/90/120min) werden zusammengefasst.
    """
    groups: dict[str, dict] = {}
    for s in slots:
        key = grouped_slot_key(s)
        if key not in groups:
            groups[key] = {
                "Datum": s["Datum"],
                "Platz": s["Platz"],
                "Typ": s["Typ"],
                "Startzeit": s["Startzeit"],
                "Dauern": [],
                "Preise": [],
            }
        groups[key]["Dauern"].append(s["Dauer"])
        groups[key]["Preise"].append(s["Preis"])

    result = list(groups.values())
    # Dauern sortieren
    for g in result:
        combined = sorted(zip(g["Dauern"], g["Preise"]), key=lambda x: x[0])
        g["Dauern"] = [c[0] for c in combined]
        g["Preise"] = [c[1] for c in combined]

    result.sort(key=lambda r: (r["Datum"], r["Startzeit"], r["Platz"]))
    return result


def filter_slots_for_user(slots: list[dict], user_filter: dict) -> list[dict]:
    """Filtert Slots nach den User-Präferenzen."""
    weekdays = set(user_filter.get("weekdays", [0, 1, 2, 3, 4, 5, 6]))
    earliest = user_filter.get("earliest", "00:00")
    latest = user_filter.get("latest", "23:59")

    t_earliest = datetime.strptime(earliest, "%H:%M").time()
    t_latest = datetime.strptime(latest, "%H:%M").time()

    filtered = []
    for s in slots:
        # Court-Typ prüfen
        include_indoor = user_filter.get("include_indoor", True)
        include_outdoor = user_filter.get("include_outdoor", True)
        slot_type = s.get("Typ", "")
        if slot_type == "indoor" and not include_indoor:
            continue
        if slot_type == "outdoor" and not include_outdoor:
            continue

        # Wochentag prüfen
        try:
            dt = datetime.strptime(s["Datum"], "%Y-%m-%d")
            if dt.weekday() not in weekdays:
                continue
        except ValueError:
            continue

        # Zeit prüfen
        try:
            slot_time = datetime.strptime(s["Startzeit"][:5], "%H:%M").time()
            if slot_time < t_earliest or slot_time > t_latest:
                continue
        except ValueError:
            continue

        filtered.append(s)
    return filtered


# ═══════════════════════════════════════════════════════════════════
# Message Formatting
# ═══════════════════════════════════════════════════════════════════
def format_grouped_slots(grouped: list[dict], header: str = "🎾 *Neue Plätze verfügbar!*") -> str:
    lines = [header, ""]

    by_date: dict[str, list[dict]] = {}
    for s in grouped:
        by_date.setdefault(s["Datum"], []).append(s)

    for datum in sorted(by_date.keys()):
        dt = datetime.strptime(datum, "%Y-%m-%d")
        wd = WEEKDAY_FULL_DE.get(dt.weekday(), "")
        date_fmt = dt.strftime("%d.%m.")
        lines.append(f"📅  *{wd}, {date_fmt}*")

        for s in by_date[datum]:
            start = s["Startzeit"][:5]
            typ_icon = "🏠" if s.get("Typ") == "indoor" else "🌳"
            dauern = "/".join(str(d) for d in s.get("Dauern", []))
            lines.append(f"🕐 *{start}* · {typ_icon} {s['Platz']} · {dauern}min")

        lines.append("")

    return "\n".join(lines)


BOOKING_BUTTON = {"inline_keyboard": [[{
    "text": "📝 Jetzt buchen",
    "url": "https://playtomic.io/tenant/5bb4ad71-dbd9-499e-88fb-c9a5e7df6db6?utm_source=app_ios&utm_campaign=share"
}]]}


def format_filter_summary(f: dict) -> str:
    """Zeigt den aktuellen Filter schön an."""
    days = f.get("weekdays", [0, 1, 2, 3, 4, 5, 6])
    day_labels = [WEEKDAYS_DE[d] for d in sorted(days)]
    indoor = f.get("include_indoor", True)
    outdoor = f.get("include_outdoor", True)
    if indoor and outdoor:
        court_label = "Indoor + Outdoor"
    elif indoor:
        court_label = "Nur Indoor"
    else:
        court_label = "Nur Outdoor"
    return (
        f"📋 *Dein Filter:*\n"
        f"📆 Wochentage: {', '.join(day_labels)}\n"
        f"🕐 Früheste Startzeit: {f.get('earliest', '08:00')}\n"
        f"🕐 Späteste Startzeit: {f.get('latest', '22:00')}\n"
        f"🏟 Plätze: {court_label}"
    )


# ═══════════════════════════════════════════════════════════════════
# Inline Keyboard Helpers
# ═══════════════════════════════════════════════════════════════════
def build_weekday_keyboard(selected: list[int]) -> dict:
    """Erstellt eine Inline-Tastatur für Wochentag-Auswahl."""
    buttons = []
    row1 = []
    row2 = []
    for i, label in enumerate(WEEKDAYS_DE):
        check = "✅ " if i in selected else ""
        btn = {"text": f"{check}{label}", "callback_data": f"wd_{i}"}
        if i < 4:
            row1.append(btn)
        else:
            row2.append(btn)
    buttons.append(row1)
    buttons.append(row2)
    buttons.append([{"text": "✅ Alle auswählen", "callback_data": "wd_all"}])
    buttons.append([{"text": "▶️ Weiter", "callback_data": "wd_done"}])
    return {"inline_keyboard": buttons}


# ═══════════════════════════════════════════════════════════════════
# Conversation State Manager
# ═══════════════════════════════════════════════════════════════════
class ConversationManager:
    """Verwaltet den Setup-Dialog-Zustand pro User."""

    def __init__(self):
        self._lock = threading.Lock()
        self._states: dict[str, dict] = {}

    def start_setup(self, chat_id: str):
        with self._lock:
            self._states[chat_id] = {
                "state": STATE_IDLE,
                "weekdays": list(range(7)),
                "earliest": "08:00",
                "latest": "22:00",
                "include_indoor": True,
                "include_outdoor": True,
                "msg_id": None,
            }

    def get(self, chat_id: str) -> dict | None:
        with self._lock:
            return self._states.get(chat_id)

    def update(self, chat_id: str, **kwargs):
        with self._lock:
            if chat_id in self._states:
                self._states[chat_id].update(kwargs)

    def remove(self, chat_id: str):
        with self._lock:
            self._states.pop(chat_id, None)

    def is_in_setup(self, chat_id: str) -> bool:
        with self._lock:
            return chat_id in self._states


# ═══════════════════════════════════════════════════════════════════
# Bot Command Handler (Thread 1)
# ═══════════════════════════════════════════════════════════════════
def run_bot(bot: TelegramBot, subscribers: SubscriberManager, config: dict, state: dict):
    log.info("🤖 Bot-Thread gestartet")
    convos = ConversationManager()

    while state["running"]:
        try:
            updates = bot.get_updates(timeout=5)
        except Exception:
            time.sleep(2)
            continue

        for update in updates:
            # ── Callback Queries (Inline Button Clicks) ──
            cb = update.get("callback_query")
            if cb:
                cb_id = cb["id"]
                chat_id = str(cb["message"]["chat"]["id"])
                msg_id = cb["message"]["message_id"]
                data = cb.get("data", "")

                conv = convos.get(chat_id)
                if not conv:
                    bot.answer_callback(cb_id, "⏰ Session abgelaufen. Bitte /start oder /filter erneut senden.")
                    continue

                # Wochentag togglen
                if data.startswith("wd_"):
                    if data == "wd_done":
                        if not conv["weekdays"]:
                            bot.answer_callback(cb_id, "⚠️ Mindestens einen Tag auswählen!")
                            continue
                        bot.answer_callback(cb_id, "✅")
                        convos.update(chat_id, state=STATE_AWAITING_EARLIEST)
                        days_str = ", ".join(WEEKDAYS_DE[d] for d in sorted(conv["weekdays"]))
                        bot.send_message(chat_id,
                            f"✅ Wochentage: {days_str}\n\n"
                            "🕐 *Früheste Startzeit?*\n"
                            "Bitte im Format `HH:MM` eingeben (z.B. `17:00`)",
                        )
                    elif data == "wd_all":
                        convos.update(chat_id, weekdays=list(range(7)))
                        bot.answer_callback(cb_id, "Alle ausgewählt")
                        bot.edit_message(chat_id, msg_id,
                            "📆 *An welchen Tagen möchtest du spielen?*\n"
                            "Tippe auf die Tage zum An-/Abwählen:",
                            reply_markup=build_weekday_keyboard(list(range(7))),
                        )
                    else:
                        day_num = int(data[3:])
                        wd = conv["weekdays"]
                        if day_num in wd:
                            wd.remove(day_num)
                        else:
                            wd.append(day_num)
                            wd.sort()
                        convos.update(chat_id, weekdays=wd)
                        bot.answer_callback(cb_id, f"{WEEKDAYS_DE[day_num]} {'✅' if day_num in wd else '❌'}")
                        bot.edit_message(chat_id, msg_id,
                            "📆 *An welchen Tagen möchtest du spielen?*\n"
                            "Tippe auf die Tage zum An-/Abwählen:",
                            reply_markup=build_weekday_keyboard(wd),
                        )

                # Court-Typ Auswahl
                elif data.startswith("ct_"):
                    if data == "ct_indoor":
                        convos.update(chat_id, include_indoor=True, include_outdoor=False)
                        label = "🏠 Nur Indoor"
                    elif data == "ct_outdoor":
                        convos.update(chat_id, include_indoor=False, include_outdoor=True)
                        label = "🌳 Nur Outdoor"
                    else:  # ct_both
                        convos.update(chat_id, include_indoor=True, include_outdoor=True)
                        label = "✅ Indoor + Outdoor"
                    bot.answer_callback(cb_id, label)

                    # Setup abschließen!
                    final_conv = convos.get(chat_id)
                    filter_cfg = {
                        "weekdays": final_conv["weekdays"],
                        "earliest": final_conv["earliest"],
                        "latest": final_conv["latest"],
                        "include_indoor": final_conv["include_indoor"],
                        "include_outdoor": final_conv["include_outdoor"],
                    }
                    first_name = ""
                    username = ""
                    # Name aus subscriber holen falls vorhanden
                    if subscribers.is_subscribed(chat_id):
                        all_data = subscribers.get_all()
                        sub = all_data.get(chat_id, {})
                        name = sub.get("name", "User")
                    else:
                        name = "User"
                    subscribers.subscribe(chat_id, name, filter_cfg)
                    convos.remove(chat_id)

                    summary = format_filter_summary(filter_cfg)
                    bot.send_message(chat_id,
                        "🎉 *Setup abgeschlossen!*\n\n"
                        f"{summary}\n\n"
                        "Du erhältst ab jetzt Benachrichtigungen für "
                        "Plätze die deinen Kriterien entsprechen.\n\n"
                        "📋 *Befehle:*\n"
                        "/filter — Filter ändern\n"
                        "/check — Sofort prüfen\n"
                        "/status — Status anzeigen\n"
                        "/stop — Deaktivieren"
                    )
                    log.info(f"✅ Filter konfiguriert für {name}: {filter_cfg}")

                continue

            # ── Text Messages ──
            msg = update.get("message")
            if not msg:
                continue

            chat_id = str(msg["chat"]["id"])
            text = msg.get("text", "").strip()
            first_name = msg.get("from", {}).get("first_name", "User")
            username = msg.get("from", {}).get("username", "")
            name = f"{first_name}" + (f" (@{username})" if username else "")

            # Check ob wir in einem Setup-Dialog sind
            conv = convos.get(chat_id)
            if conv and conv["state"] != STATE_IDLE:
                if text.startswith("/"):
                    # Abbruch des Setups bei neuem Command
                    convos.remove(chat_id)
                    # Fall through zum Command handling
                else:
                    # Setup-Antworten verarbeiten
                    if conv["state"] == STATE_AWAITING_EARLIEST:
                        # Früheste Startzeit parsen
                        try:
                            datetime.strptime(text, "%H:%M")
                            convos.update(chat_id, earliest=text, state=STATE_AWAITING_LATEST)
                            bot.send_message(chat_id,
                                f"✅ Früheste Startzeit: {text}\n\n"
                                "🕐 *Späteste Startzeit?*\n"
                                "Bitte im Format `HH:MM` eingeben (z.B. `22:00`)",
                            )
                        except ValueError:
                            bot.send_message(chat_id,
                                "⚠️ Bitte im Format `HH:MM` eingeben (z.B. `17:00`)"
                            )
                        continue

                    elif conv["state"] == STATE_AWAITING_LATEST:
                        try:
                            datetime.strptime(text, "%H:%M")
                            convos.update(chat_id, latest=text, state=STATE_AWAITING_COURT_TYPE)

                            # Court-Typ Inline Keyboard zeigen
                            court_keyboard = {"inline_keyboard": [
                                [{"text": "🏠 Nur Indoor", "callback_data": "ct_indoor"}],
                                [{"text": "🌳 Nur Outdoor", "callback_data": "ct_outdoor"}],
                                [{"text": "✅ Indoor + Outdoor", "callback_data": "ct_both"}],
                            ]}
                            bot.send_message(chat_id,
                                f"✅ Späteste Startzeit: {text}\n\n"
                                "🏟 *Welche Plätze möchtest du?*",
                                reply_markup=court_keyboard,
                            )
                        except ValueError:
                            bot.send_message(chat_id,
                                "⚠️ Bitte im Format `HH:MM` eingeben (z.B. `22:00`)"
                            )
                        continue

            # ── Commands ──
            if text == "/start" or text == "/filter":
                # Setup starten (auch für existierende Subscriber)
                convos.start_setup(chat_id)
                # Bestehenden Filter laden falls vorhanden
                if subscribers.is_subscribed(chat_id):
                    existing = subscribers.get_filter(chat_id)
                    convos.update(chat_id, weekdays=existing.get("weekdays", list(range(7))))

                if text == "/start" and not subscribers.is_subscribed(chat_id):
                    bot.send_message(chat_id,
                        "🎾 *Willkommen beim Padel Monitor!*\n\n"
                        "Lass uns deinen Filter einrichten, damit du nur "
                        "relevante Plätze bekommst.\n"
                    )

                conv = convos.get(chat_id)
                bot.send_message(chat_id,
                    "📆 *An welchen Tagen möchtest du spielen?*\n"
                    "Tippe auf die Tage zum An-/Abwählen:",
                    reply_markup=build_weekday_keyboard(conv["weekdays"]),
                )

            elif text == "/stop":
                convos.remove(chat_id)
                was_sub = subscribers.unsubscribe(chat_id)
                if was_sub:
                    bot.send_message(chat_id,
                        "🔕 *Monitoring deaktiviert.*\n"
                        "Du erhältst keine Benachrichtigungen mehr.\n\n"
                        "Jederzeit mit /start wieder aktivieren!"
                    )
                else:
                    bot.send_message(chat_id,
                        "ℹ️ Du warst nicht registriert.\nMit /start kannst du dich anmelden."
                    )

            elif text == "/status":
                if subscribers.is_subscribed(chat_id):
                    f = subscribers.get_filter(chat_id)
                    mon = config["monitor"]
                    summary = format_filter_summary(f)
                    bot.send_message(chat_id,
                        "📊 *Padel Monitor Status*\n\n"
                        f"🏟 {mon['tenant_name']}\n"
                        f"⏱ Check alle {mon['interval_seconds']}s\n"
                        f"📆 {mon['days_ahead']} Tage voraus\n"
                        f"🔄 Bisherige Checks: {state.get('check_count', 0)}\n\n"
                        f"{summary}\n\n"
                        "Filter ändern: /filter"
                    )
                else:
                    bot.send_message(chat_id,
                        "ℹ️ Du bist nicht registriert.\nMit /start kannst du dich anmelden."
                    )

            elif text == "/check":
                if not subscribers.is_subscribed(chat_id):
                    bot.send_message(chat_id, "ℹ️ Bitte zuerst mit /start registrieren.")
                    continue

                bot.send_message(chat_id, "🔍 Prüfe freie Plätze...")
                try:
                    rows = query_availability(config)
                    user_filter = subscribers.get_filter(chat_id)
                    filtered = filter_slots_for_user(rows, user_filter)
                    grouped = group_slots(filtered)

                    if grouped:
                        msg_text = format_grouped_slots(
                            grouped[:30],
                            header=f"🎾 *{len(grouped)} freie Slots für dich:*"
                        )
                        if len(grouped) > 30:
                            msg_text += f"\n\n_(und {len(grouped) - 30} weitere...)_"
                        bot.send_message(chat_id, msg_text, reply_markup=BOOKING_BUTTON)
                    else:
                        bot.send_message(chat_id,
                            "😔 Aktuell keine freien Plätze mit deinen Filtern.\n\n"
                            "Filter ändern: /filter"
                        )
                except Exception as e:
                    bot.send_message(chat_id, f"⚠️ Fehler: {e}")

            # Alle anderen Nachrichten (ohne /) ignorieren


# ═══════════════════════════════════════════════════════════════════
# Monitor Loop (Thread 2)
# ═══════════════════════════════════════════════════════════════════
def run_monitor(bot: TelegramBot, subscribers: SubscriberManager, config: dict, state: dict):
    mon = config["monitor"]
    interval = mon.get("interval_seconds", 30)
    # Alten Snapshot löschen → erster Check erstellt frische Baseline
    if SNAPSHOT_PATH.exists():
        SNAPSHOT_PATH.unlink()
        log.info("🗑️ Alter Snapshot gelöscht — starte mit frischer Baseline")
    detector = ChangeDetector(SNAPSHOT_PATH)

    log.info(f"🔍 Monitor-Thread gestartet — Check alle {interval}s")
    time.sleep(3)

    while state["running"]:
        state["check_count"] = state.get("check_count", 0) + 1
        check_nr = state["check_count"]
        ts = datetime.now().strftime("%H:%M:%S")

        try:
            rows = query_availability(config)
            new_slots, removed_slots, is_first = detector.check(rows)

            if is_first:
                log.info(f"[#{check_nr} {ts}] 📊 Erster Check — {len(rows)} Slots, Snapshot gespeichert.")
            else:
                log.info(
                    f"[#{check_nr} {ts}] 📊 {len(rows)} Slots | "
                    f"🆕 {len(new_slots)} neu | ❌ {len(removed_slots)} weg"
                )

            # Bei neuen Slots → pro User filtern und senden
            if new_slots and not is_first:
                all_subs = subscribers.get_all()
                if all_subs:
                    sent_total = 0
                    for chat_id, sub_data in all_subs.items():
                        user_filter = sub_data.get("filter", DEFAULT_FILTER)
                        user_slots = filter_slots_for_user(new_slots, user_filter)
                        if user_slots:
                            grouped = group_slots(user_slots)
                            msg = format_grouped_slots(grouped)
                            if bot.send_message(chat_id, msg, reply_markup=BOOKING_BUTTON):
                                sent_total += 1
                    if sent_total:
                        log.info(f"📲 → {sent_total}/{len(all_subs)} Empfänger benachrichtigt")
                else:
                    log.info("📲 Neue Slots, aber keine Subscriber aktiv.")

        except Exception as e:
            log.error(f"[#{check_nr}] ⚠️ Fehler: {e}")

        for _ in range(interval):
            if not state["running"]:
                break
            time.sleep(1)


# ═══════════════════════════════════════════════════════════════════
# Main
# ═══════════════════════════════════════════════════════════════════
def main():
    print()
    print("═" * 55)
    print("  🎾  Padel Monitor Bot v2")
    print("═" * 55)
    print()

    config = load_config()
    token = config.get("bot_token", "")
    if not token:
        log.error("Kein bot_token in telegram_config.json!")
        sys.exit(1)

    mon = config["monitor"]
    log.info(f"Tenant:   {mon['tenant_name']}")
    log.info(f"Interval: {mon['interval_seconds']}s")
    log.info(f"Filter:   {'Indoor' if mon['include_indoor'] else ''} {'Outdoor' if mon['include_outdoor'] else ''}")
    log.info(f"Filter:   per-User (Indoor/Outdoor, Zeiten, Wochentage)")
    log.info(f"Tage:     {mon['days_ahead']} Tage voraus")
    print()

    bot = TelegramBot(token)
    subscribers_mgr = SubscriberManager(SUBSCRIBERS_PATH)

    log.info(f"👥 {subscribers_mgr.count()} aktive Subscriber geladen")

    shared_state = {"running": True, "check_count": 0}

    bot_thread = threading.Thread(
        target=run_bot, args=(bot, subscribers_mgr, config, shared_state), daemon=True
    )
    monitor_thread = threading.Thread(
        target=run_monitor, args=(bot, subscribers_mgr, config, shared_state), daemon=True
    )

    bot_thread.start()
    monitor_thread.start()

    log.info("✅ Bot + Monitor laufen! Stoppen mit Ctrl+C")
    print()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print()
        log.info("⏹️ Wird gestoppt...")
        shared_state["running"] = False
        bot_thread.join(timeout=10)
        monitor_thread.join(timeout=10)
        log.info(f"Gestoppt nach {shared_state['check_count']} Checks.")
        log.info(f"👥 {subscribers_mgr.count()} aktive Subscriber")


if __name__ == "__main__":
    main()
