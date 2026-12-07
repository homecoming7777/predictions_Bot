"""
WhatsApp group announcement (Green API).

When the bot imports a new gameweek, it posts ONE message in the
players' WhatsApp group: gameweek number, prediction deadline, the
matches and the site link - the reminder that used to be sent by hand.

Settings (GitHub secrets):
    GREEN_API_ID_INSTANCE      idInstance from console.green-api.com
    GREEN_API_TOKEN_INSTANCE   apiTokenInstance
    GREEN_API_URL              apiUrl shown in the console
                               (default https://api.green-api.com)
    WHATSAPP_GROUP_ID          group chat id, ends with @g.us
                               (when empty, the email report lists your
                               groups and their ids so you can copy it)
    WHATSAPP_ANNOUNCE_ENABLED  "false" to turn the announcement off

Never raises: the outcome is recorded on result["whatsapp"].
"""

from datetime import datetime
from zoneinfo import ZoneInfo
import os

import requests


DAYS_FR = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]
MONTHS_FR = [
    "janvier", "février", "mars", "avril", "mai", "juin", "juillet",
    "août", "septembre", "octobre", "novembre", "décembre",
]


def _env(name, default=""):
    return (os.getenv(name) or default).strip()


def settings():
    return {
        "id": _env("GREEN_API_ID_INSTANCE"),
        "token": _env("GREEN_API_TOKEN_INSTANCE"),
        "url": _env("GREEN_API_URL", "https://api.green-api.com").rstrip("/"),
        "group": _env("WHATSAPP_GROUP_ID"),
        "enabled": _env("WHATSAPP_ANNOUNCE_ENABLED", "true").lower()
        not in ("0", "false", "no", "off"),
    }


def _endpoint(s, method):
    return f"{s['url']}/waInstance{s['id']}/{method}/{s['token']}"


def _parse_local(value, tz):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz))
    return dt.astimezone(ZoneInfo(tz))


def _fmt_day_time(dt):
    return f"{DAYS_FR[dt.weekday()]} {dt.day} {MONTHS_FR[dt.month - 1]} à {dt:%H:%M}"


def build_message(feed, deadline, site_url):
    """Text of the group announcement. `deadline` is site-local text or None."""

    tz = feed.get("site_timezone") or "Africa/Casablanca"
    gw = feed.get("gameweek")
    deadline_dt = _parse_local(deadline, tz)

    lines = [f"⚽ *GW{gw} est disponible !* Les pronostics sont ouverts.", ""]

    if deadline_dt:
        lines.append(f"⏰ *Deadline : {_fmt_day_time(deadline_dt)}*")
    else:
        first = feed.get("first_kickoff_utc")
        first_dt = _parse_local(first, tz) if first else None
        if first_dt:
            lines.append(f"⏰ *Premier match : {_fmt_day_time(first_dt)}* - pronostiquez avant !")
    lines.append("")

    pl = [m for m in feed.get("matches") or []
          if (m.get("competition") or "").strip().casefold() == "premier league"]
    other = [m for m in feed.get("matches") or [] if m not in pl]

    def match_line(m):
        line = f"• {m.get('home_team')} - {m.get('away_team')}"
        if m.get("competition") and m in other:
            line += f" ({m.get('competition')})"
        return line

    if pl:
        lines.append("🏴 *Premier League*")
        lines.extend(match_line(m) for m in pl)
        lines.append("")
    if other:
        lines.append("🌍 *Other Leagues*")
        lines.extend(match_line(m) for m in other)
        lines.append("")

    if site_url:
        lines.append(f"👉 {site_url}")
    lines.append("Bonne chance à tous ! 🍀")

    return "\n".join(lines)


def list_groups(s, timeout=30):
    """[(name, id)] of the WhatsApp groups the linked number is in."""

    resp = requests.get(_endpoint(s, "getContacts"), timeout=timeout)
    resp.raise_for_status()
    groups = []
    for c in resp.json() or []:
        cid = str(c.get("id") or "")
        if cid.endswith("@g.us") or c.get("type") == "group":
            groups.append((c.get("name") or c.get("contactName") or "?", cid))
    return groups


def send_text(s, chat_id, text, timeout=30):
    resp = requests.post(
        _endpoint(s, "sendMessage"),
        json={"chatId": chat_id, "message": text},
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()


def _site_deadline(site, gameweek):
    """Deadline of `gameweek` from the site's gameweek_report, or None."""

    try:
        report = site.api("gameweek_report")
        if report.get("gameweek") is not None and int(report["gameweek"]) == int(gameweek):
            return report.get("deadline")
    except Exception:
        pass
    return None


def announce_new_gameweek(site, config, feed, result, dry=False):
    """Post the new gameweek announcement in the WhatsApp group."""

    out = {}
    result["whatsapp"] = out

    try:
        s = settings()

        if not s["id"] or not s["token"]:
            out["status"] = "not configured"
            return
        if not s["enabled"]:
            out["status"] = "disabled"
            return
        if not feed or not feed.get("matches"):
            out["status"] = "no matches"
            return

        if not s["group"]:
            out["status"] = "WHATSAPP_GROUP_ID missing"
            out["groups"] = [
                {"name": name, "id": gid} for name, gid in list_groups(s)
            ]
            return

        deadline = feed.get("deadline_site_time") or _site_deadline(site, feed["gameweek"])
        text = build_message(feed, deadline, getattr(config, "website_url", ""))
        out["message"] = text

        if dry:
            out["status"] = "preview (not sent)"
            return

        response = send_text(s, s["group"], text)
        out["status"] = "sent"
        out["id_message"] = (response or {}).get("idMessage")

    except Exception as exc:
        out["status"] = "error"
        out["error"] = f"{type(exc).__name__}: {exc}"
