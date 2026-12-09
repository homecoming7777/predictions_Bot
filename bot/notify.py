"""
Notifications.

The run report is delivered by EMAIL (SMTP), gap-gated: suppressed
while the gap between the last match of the gameweek that just ended
and the first match of the next gameweek is bigger than
REPORT_GAP_HOURS.

A failed or unconfigured send must never fail the bot run - every
function here swallows its own errors and just records what happened
onto the `result` dict for the JSON report.
"""

import mimetypes
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path


def _fmt_gw(value):
    return f"GW{value}" if value is not None else "GW?"


def admin_task_lines(result: dict) -> list:
    """Kickoff changes, matches that stopped blocking, auto-picked matches."""

    lines = []
    results_data = result.get("results") or {}

    wa = result.get("whatsapp") or {}
    if wa.get("status") == "sent":
        lines.append("WhatsApp group: new gameweek announced.")
    elif wa.get("status") == "WHATSAPP_GROUP_ID missing":
        lines.append(
            "WhatsApp group NOT announced: add the secret WHATSAPP_GROUP_ID. "
            "Your groups (name -> id):"
        )
        for g in (wa.get("groups") or [])[:30]:
            lines.append(f"  - {g.get('name')} -> {g.get('id')}")
    elif wa.get("status") == "error":
        lines.append(f"WARNING WhatsApp announcement failed: {wa.get('error')}")

    admin = result.get("admin_api") or {}
    if admin.get("enabled"):
        if admin.get("ok"):
            lines.append(f"Admin API: OK ({admin.get('teams', 0)} Other Leagues teams known)")
        else:
            lines.append(
                "WARNING Admin API (bot_admin_api.php) not working: "
                f"{admin.get('error')}. Check the uploaded files and BOT_ADMIN_TOKEN."
            )

    given_up = results_data.get("given_up") or []
    if given_up:
        lines.append(
            "ACTION NEEDED - no longer blocking the next gameweek "
            "(enter the score in myAdmin, or leave it empty if postponed):"
        )
        for m in given_up[:10]:
            why = (
                "postponed" if m.get("reason") == "postponed"
                else "no automatic result source"
            )
            lines.append(
                f"  - {m.get('home_team')} vs {m.get('away_team')} "
                f"({m.get('competition') or '?'}, {m.get('match_date') or '?'}) - {why}"
            )

    sync = results_data.get("kickoff_sync") or {}
    for c in (sync.get("changed") or [])[:10]:
        lines.append(
            f"Kickoff moved: {c.get('home_team')} vs {c.get('away_team')} "
            f"{c.get('old_match_date')} -> {c.get('new_match_date')}"
            + (" (preview)" if c.get("preview") else "")
            + (f" | GW deadline now {c.get('new_deadline')}" if c.get("deadline_changed") else "")
        )
    for c in (sync.get("rejected") or [])[:5]:
        lines.append(
            f"Kickoff change NOT applied: {c.get('home_team')} vs {c.get('away_team')} "
            f"-> {c.get('new_match_date')} ({c.get('reason')}). Please check it."
        )

    auto = result.get("other_leagues_auto") or {}
    rows = auto.get("added") or (auto.get("picked") if auto.get("preview") else None) or []
    if rows:
        verb = "would add" if auto.get("preview") else "added"
        lines.append(
            f"Other Leagues: bot {verb} {len(rows)} match(es) to "
            f"{_fmt_gw(auto.get('gameweek'))} (edit in manage_other_matches.php "
            "before the deadline if you want):"
        )
        for r in rows:
            new = r.get("new_team_names") or []
            lines.append(
                f"  - {r.get('home_team')} vs {r.get('away_team')} "
                f"({r.get('competition')}, {r.get('match_date')})"
                + (f" | new team name(s): {', '.join(new)}" if new else "")
            )
    if auto.get("source") and auto.get("added"):
        lines.append(f"Other Leagues matches chosen by: {auto.get('source')}")
    suggested = auto.get("suggested") or []
    if suggested:
        verb = "would suggest" if auto.get("preview") else "suggested"
        lines.append(
            f"Other Leagues: bot {verb} {len(suggested)} match(es) for "
            f"{_fmt_gw(auto.get('gameweek'))}. Choose by {auto.get('choose_by')} "
            "(Run workflow -> \"Other Leagues matches\", e.g. 2,5,7,11,14):"
        )
        for r in suggested:
            lines.append(
                f"  {r.get('n'):>2}. {r.get('home_team')} vs {r.get('away_team')} "
                f"({r.get('competition')}, {r.get('match_date')})"
            )
        mail = auto.get("suggestions_email") or {}
        if mail and not mail.get("sent"):
            lines.append(f"WARNING suggestions email not sent: {mail.get('detail')}")
    waiting = auto.get("waiting_for_choice") or {}
    if waiting:
        lines.append(
            f"Other Leagues: waiting for your choice for {_fmt_gw(auto.get('gameweek'))} "
            f"(bot's own picks added automatically after {waiting.get('choose_by')})."
        )
    for err in (auto.get("errors") or [])[:3]:
        lines.append(f"Other Leagues auto-pick problem: {err}")

    return lines


def build_report_message(result: dict) -> str:
    lines = []

    lines.append("Prediction Site Bot")
    lines.append(f"Mode: {result.get('mode', '?')}")
    lines.append(f"Status: {result.get('status', '?')}")

    if result.get("website_latest_gameweek") is not None:
        lines.append(
            f"Checked: {_fmt_gw(result['website_latest_gameweek'])}"
        )

    results_data = result.get("results") or {}

    if results_data:
        updated = (
            results_data.get("updated")
            or results_data.get("would_update")
            or []
        )
        waiting = results_data.get("waiting") or []
        discrepancies = results_data.get("discrepancies") or []
        pl_pending = results_data.get("pending_before_premier_league")
        other_pending = results_data.get("pending_before_other_leagues")

        lines.append(
            f"Results: {len(updated)} updated, "
            f"{len(waiting)} waiting, "
            f"{len(discrepancies)} discrepancies"
        )

        if pl_pending is not None or other_pending is not None:
            lines.append(f"  Premier League pending: {pl_pending or 0}")
            lines.append(f"  Other Leagues pending: {other_pending or 0}")

        if updated:
            lines.append("Updated matches:")
            for u in updated[:20]:
                lines.append(
                    f"  - {u.get('home_team')} "
                    f"{u.get('home_score')}-{u.get('away_score')} "
                    f"{u.get('away_team')}"
                )

        if discrepancies:
            lines.append("Discrepancies found - blocked for safety:")
            for d in discrepancies[:5]:
                lines.append(
                    f"  - {d.get('home_team')} vs {d.get('away_team')}: "
                    f"FPL {d.get('fpl')} / Sportmonks {d.get('sportmonks')}"
                    + (f" / ESPN {d.get('espn')}" if d.get('espn') else "")
                    + (
                        f" / football-data {d.get('football_data')}"
                        if d.get('football_data') else ""
                    )
                )

        manual_reason = "decided_after_extra_time_or_penalties"
        manual = [
            w for w in waiting
            if manual_reason in (w.get("espn"), w.get("football_data"))
        ]
        if manual:
            lines.append("Need manual entry (extra time / penalties):")
            for w in manual[:10]:
                lines.append(f"  - {w.get('home_team')} vs {w.get('away_team')}")

        # Only flag "not found" when no Other Leagues source found it.
        espn_missing = {m.get("match_id") for m in results_data.get("espn_not_found") or []}
        fd_missing = {m.get("match_id") for m in results_data.get("football_data_not_found") or []}
        espn_ok = (results_data.get("espn_api") or {}).get("errors", 0) == 0
        fd_on = (results_data.get("football_data_api") or {}).get("enabled")

        not_found = [
            m for m in (
                results_data.get("football_data_not_found")
                or results_data.get("espn_not_found")
                or []
            )
            if (not espn_ok or m.get("match_id") in espn_missing)
            and (not fd_on or m.get("match_id") in fd_missing)
        ]
        espn_stats = results_data.get("espn_api") or {}
        if (
            not fd_on
            and espn_stats.get("checked")
            and espn_stats.get("errors") == espn_stats.get("checked")
        ):
            lines.append(
                "WARNING: Other Leagues results unavailable (ESPN refused "
                "the requests). Add the FOOTBALL_DATA_API_TOKEN secret."
            )

        if not_found:
            lines.append("Other Leagues matches not found (check team names):")
            for m in not_found[:10]:
                lines.append(
                    f"  - {m.get('home_team')} vs {m.get('away_team')} "
                    f"({m.get('competition') or '?'}, {m.get('match_date') or '?'})"
                )

    lines.extend(admin_task_lines(result))

    if result.get("next_gameweek_added") is not None:
        lines.append(
            f"{_fmt_gw(result['next_gameweek_added'])} imported and verified."
        )
    elif (
        result.get("target_gameweek") is not None
        and result.get("status") == "STOPPED"
    ):
        lines.append(
            f"{_fmt_gw(result['target_gameweek'])} already existed. No changes."
        )

    if result.get("report_gap_hours") is not None:
        lines.append(
            f"Gap to next kickoff: {result['report_gap_hours']:.1f}h"
        )

    if result.get("monitor_report"):
        lines.append("")
        lines.append("-- ACTIVITY / DEADLINE MONITOR --")
        lines.append(result["monitor_report"])
        lines.append("")

    if result.get("message"):
        lines.append(result["message"])

    if result.get("error"):
        lines.append(f"Error: {result['error']}")

    return "\n".join(lines)


def build_email_subject(result: dict) -> str:
    gameweek = (
        result.get("next_gameweek_added")
        or result.get("target_gameweek")
        or result.get("website_latest_gameweek")
    )

    return (
        f"[FPL Bot] {_fmt_gw(gameweek)} - "
        f"{result.get('status', 'UNKNOWN')}"
    )


def _attach_file(message: EmailMessage, path) -> None:
    file_path = Path(path)

    if not file_path.is_file():
        return

    guessed, _ = mimetypes.guess_type(file_path.name)

    maintype, _, subtype = (
        guessed or "application/octet-stream"
    ).partition("/")

    message.add_attachment(
        file_path.read_bytes(),
        maintype=maintype,
        subtype=subtype or "octet-stream",
        filename=file_path.name,
    )


def _smtp_settings(config):
    host = (getattr(config, "smtp_host", "") or "").strip()
    port = int(getattr(config, "smtp_port", 587) or 587)
    username = (getattr(config, "smtp_user", "") or "").strip()
    password = getattr(config, "smtp_password", "") or ""
    mail_from = (getattr(config, "email_from", "") or "").strip() or username
    mail_to_raw = (getattr(config, "email_to", "") or "").strip()

    recipients = [
        address.strip()
        for address in mail_to_raw.replace(";", ",").split(",")
        if address.strip()
    ]

    return host, port, username, password, mail_from, recipients


def _deliver(config, message, host, port, username, password):
    context = ssl.create_default_context()

    use_ssl = bool(getattr(config, "smtp_use_ssl", False)) or port == 465

    if use_ssl:
        with smtplib.SMTP_SSL(
            host,
            port,
            context=context,
            timeout=30,
        ) as server:
            if username:
                server.login(username, password)

            server.send_message(message)

        return

    with smtplib.SMTP(host, port, timeout=30) as server:
        server.ehlo()

        if bool(getattr(config, "smtp_use_tls", True)):
            server.starttls(context=context)
            server.ehlo()

        if username:
            server.login(username, password)

        server.send_message(message)


def send_simple_email(config, subject: str, body: str):
    """
    Send a standalone plain-text email using the SAME SMTP settings as
    the existing run report. Used by the activity / deadline monitor.

    Returns (sent: bool, detail: str). Never raises.
    """

    (
        host,
        port,
        username,
        password,
        mail_from,
        recipients,
    ) = _smtp_settings(config)

    if not host or not password or not mail_from or not recipients:
        return False, (
            "SMTP_HOST / SMTP_USER / SMTP_PASSWORD / EMAIL_TO not configured"
        )

    escaped = (
        body.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = mail_from
    message["To"] = ", ".join(recipients)
    message.set_content(body)

    message.add_alternative(
        "<html><body>"
        '<pre style="font-family:Menlo,Consolas,monospace;'
        'font-size:13px;line-height:1.5;white-space:pre-wrap;">'
        + escaped
        + "</pre></body></html>",
        subtype="html",
    )

    try:
        _deliver(config, message, host, port, username, password)
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"

    return True, ", ".join(recipients)


def send_email_report(
    config,
    result: dict,
    allow: bool = True,
    attachments=None,
) -> None:
    """
    Send the personal report by email. Skipped (without touching
    anything else) when `allow` is False - i.e. we are in the quiet
    gap between gameweeks.
    """

    if not allow:
        result["email_sent"] = False
        result["email_skipped_reason"] = (
            "Suppressed: gap to next kickoff is "
            f"{result.get('report_gap_hours', '?')}h, "
            f"above REPORT_GAP_HOURS="
            f"{getattr(config, 'report_gap_hours', 24)}h."
        )
        return

    host = (getattr(config, "smtp_host", "") or "").strip()
    port = int(getattr(config, "smtp_port", 587) or 587)
    username = (getattr(config, "smtp_user", "") or "").strip()
    password = getattr(config, "smtp_password", "") or ""
    mail_from = (getattr(config, "email_from", "") or "").strip() or username
    mail_to_raw = (getattr(config, "email_to", "") or "").strip()

    recipients = [
        address.strip()
        for address in mail_to_raw.replace(";", ",").split(",")
        if address.strip()
    ]

    if not host or not password or not mail_from or not recipients:
        result["email_sent"] = False
        result["email_skipped_reason"] = (
            "SMTP_HOST / SMTP_USER / SMTP_PASSWORD / EMAIL_TO "
            "not configured"
        )
        return

    body = build_report_message(result)

    escaped = (
        body.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )

    message = EmailMessage()
    message["Subject"] = build_email_subject(result)
    message["From"] = mail_from
    message["To"] = ", ".join(recipients)
    message.set_content(body)

    message.add_alternative(
        "<html><body>"
        '<pre style="font-family:Menlo,Consolas,monospace;'
        'font-size:13px;line-height:1.5;white-space:pre-wrap;">'
        + escaped
        + "</pre></body></html>",
        subtype="html",
    )

    for path in (attachments or []):
        try:
            _attach_file(message, path)
        except Exception:
            pass

    try:
        context = ssl.create_default_context()

        use_ssl = bool(getattr(config, "smtp_use_ssl", False)) or port == 465

        if use_ssl:
            with smtplib.SMTP_SSL(
                host,
                port,
                context=context,
                timeout=30,
            ) as server:
                if username:
                    server.login(username, password)

                server.send_message(message)

        else:
            with smtplib.SMTP(host, port, timeout=30) as server:
                server.ehlo()

                if bool(getattr(config, "smtp_use_tls", True)):
                    server.starttls(context=context)
                    server.ehlo()

                if username:
                    server.login(username, password)

                server.send_message(message)

        result["email_sent"] = True
        result["email_to"] = recipients

    except Exception as exc:
        result["email_sent"] = False
        result["email_error"] = f"{type(exc).__name__}: {exc}"