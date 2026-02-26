# 🎾 Padel Monitor Bot

Telegram-Bot der automatisch freie Padel-Plätze bei [Maba Padel Mannheim](https://playtomic.io/tenant/5bb4ad71-dbd9-499e-88fb-c9a5e7df6db6) überwacht und per Telegram benachrichtigt.

## Features

- 🔍 Automatisches Monitoring alle 30 Sekunden
- 📲 Push-Notifications bei neuen freien Plätzen
- 🎛 Interaktive Filter pro User (Wochentage, Uhrzeiten, Indoor/Outdoor)
- 👥 Mehrbenutzerfähig — jeder User hat eigene Filtereinstellungen
- 📝 Deep-Link zum direkten Buchen in der Playtomic App

## Telegram Commands

| Command | Beschreibung |
|---------|-------------|
| `/start` | Registrieren + Filter einrichten |
| `/filter` | Filter neu konfigurieren |
| `/check` | Sofort freie Plätze prüfen |
| `/status` | Monitoring-Status anzeigen |
| `/stop` | Benachrichtigungen deaktivieren |

## Setup

### 1. Bot-Token einrichten
```bash
cp telegram_config.example.json telegram_config.json
```
Trage deinen Telegram Bot-Token ein (von [@BotFather](https://t.me/botfather)).

### 2. Lokal starten
```bash
pip install requests
python3 padel_monitor.py
```

### 3. Auf fly.io deployen (24/7 kostenlos)
```bash
brew install flyctl
fly auth signup
fly launch --no-deploy
fly scale count 1
fly deploy
```

## Projektstruktur

```
├── padel_monitor.py              # Bot + Monitoring-Logik
├── telegram_config.json          # Bot-Token + Court-Config (gitignored)
├── telegram_config.example.json  # Template ohne Token
├── Dockerfile                    # Docker-Container
├── fly.toml                      # fly.io Deployment-Config
└── old/                          # Archivierte Dateien
```

## Technologie

- Python 3.9+
- [Playtomic API](https://api.playtomic.io) (öffentlich)
- [Telegram Bot API](https://core.telegram.org/bots/api)
- Hosting: [fly.io](https://fly.io) Free Tier
