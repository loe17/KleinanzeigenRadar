import html
import smtplib
import ssl
import socket
import logging
import requests
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import Dict, Any, Optional, Tuple

logger = logging.getLogger(__name__)

# --- Telegram Notifier ---

def send_telegram_notification(bot_token: str, chat_id: str, item: Dict[str, Any]) -> bool:
    """Sendet eine formatierte Benachrichtigung an einen Telegram-Chat (inkl. HTML-Escaping)."""
    if not bot_token or not chat_id:
        return False

    title = html.escape(str(item.get("title", "Neues Angebot")))
    price = html.escape(str(item.get("price", "K.A.")))
    location = html.escape(str(item.get("location", "Unbekannt")))
    url = html.escape(str(item.get("url", "")), quote=True)
    shipping = "Versand möglich" if item.get("shipping_possible") else "Nur Abholung"
    search_name = html.escape(str(item.get("search_name", "Suchauftrag")))
    match_reason = html.escape(str(item.get("match_reason", "Suchbegriff passt")))
    thumbnail = item.get("thumbnail_url")
    is_price_drop = bool(item.get("is_price_drop"))

    if is_price_drop:
        old_price = html.escape(str(item.get("old_price", "")))
        price_diff = html.escape(str(item.get("price_diff", "")))
        header_line = "<b>[KleinanzeigenRadar] Preissenkung!</b>"
        price_line = f"<b>Neuer Preis:</b> {price} (vorher <s>{old_price}</s>, {price_diff})"
    else:
        header_line = "<b>[KleinanzeigenRadar] Neuer Treffer!</b>"
        price_line = f"<b>Preis:</b> {price}"

    caption = (
        f"{header_line}\n\n"
        f"<b>{title}</b>\n"
        f"{price_line}\n"
        f"<b>Ort / Versand:</b> {location} ({shipping})\n"
        f"<b>Suchauftrag:</b> {search_name}\n"
        f"<b>Fundgrund:</b> {match_reason}\n\n"
        f"<a href='{url}'>Direkt zur Anzeige öffnen &gt;&gt;</a>"
    )

    try:
        if thumbnail and thumbnail.startswith("http"):
            # Versuche mit Foto zu senden
            photo_url = f"https://api.telegram.org/bot{bot_token}/sendPhoto"
            payload = {
                "chat_id": chat_id,
                "photo": thumbnail,
                "caption": caption,
                "parse_mode": "HTML"
            }
            res = requests.post(photo_url, data=payload, timeout=8)
            if res.status_code == 200:
                return True

        # Fallback auf normale Textnachricht
        msg_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": caption,
            "parse_mode": "HTML",
            "disable_web_page_preview": False
        }
        res = requests.post(msg_url, data=payload, timeout=8)
        return res.status_code == 200
    except Exception as e:
        logger.error(f"Fehler beim Senden der Telegram-Nachricht: {e}")
        return False

def test_telegram_connection(bot_token: str, chat_id: str) -> Dict[str, Any]:
    """Testet die Telegram-Verbindung mit einer Testnachricht."""
    if not bot_token or not chat_id:
        return {"success": False, "message": "Bot-Token oder Chat-ID fehlt."}

    text = (
        "<b>[KleinanzeigenRadar] Verbindungstest</b>\n\n"
        "Die Verbindung zu Telegram funktioniert einwandfrei!\n"
        "Neue Treffer werden ab sofort hier gemeldet."
    )
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    try:
        res = requests.post(url, data={
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML"
        }, timeout=8)
        data = res.json()
        if res.status_code == 200 and data.get("ok"):
            return {"success": True, "message": "Testnachricht erfolgreich an Telegram gesendet!"}
        else:
            return {"success": False, "message": f"Telegram-Fehler: {data.get('description', 'Unbekannt')}"}
    except Exception as e:
        return {"success": False, "message": f"Netzwerkfehler: {str(e)}"}


# --- E-Mail Notifier ---

def _send_mail_internal(smtp_settings: Dict[str, Any], item: Dict[str, Any]) -> Tuple[bool, str]:
    """Interne Hilfsfunktion: Versendet eine E-Mail und gibt Erfolg & Fehlermeldung zurück."""
    host = (smtp_settings.get("email_smtp_host") or "").strip()
    try:
        port = int(smtp_settings.get("email_smtp_port", 587))
    except (ValueError, TypeError):
        port = 587

    user = (smtp_settings.get("email_smtp_user") or "").strip()
    password = smtp_settings.get("email_smtp_password") or ""
    raw_tls = str(smtp_settings.get("email_smtp_tls", "")).lower()
    use_tls = raw_tls in ["1", "true", "ssl", "starttls", "yes"]

    # Port 465 erfordert direct SSL (SMTPS), Port 587 typischerweise STARTTLS
    is_direct_ssl = port == 465 or raw_tls == "ssl"

    from_addr = (smtp_settings.get("email_from") or user).strip()
    to_addr = (smtp_settings.get("email_to") or "").strip()

    if not host:
        return False, "SMTP-Server (Host) ist nicht konfiguriert."
    if not to_addr:
        return False, "Empfänger-E-Mail-Adresse fehlt."
    if not from_addr:
        return False, "Absender-E-Mail-Adresse fehlt."

    raw_title = str(item.get("title", "Neues Angebot"))
    raw_price = str(item.get("price", "K.A."))
    title = html.escape(raw_title)
    price = html.escape(raw_price)
    location = html.escape(str(item.get("location", "Unbekannt")))
    url = html.escape(str(item.get("url", "")), quote=True)
    shipping = "Versand möglich" if item.get("shipping_possible") else "Nur Abholung"
    search_name = html.escape(str(item.get("search_name", "Suchauftrag")))
    match_reason = html.escape(str(item.get("match_reason", "")))
    thumbnail = html.escape(str(item.get("thumbnail_url", "")), quote=True)
    is_price_drop = bool(item.get("is_price_drop"))

    if is_price_drop:
        old_price = html.escape(str(item.get("old_price", "")))
        price_diff = html.escape(str(item.get("price_diff", "")))
        subject = f"[KleinanzeigenRadar] Preissenkung: {raw_title} ({raw_price})"
        header_title = "KleinanzeigenRadar Preissenkung!"
        price_block = (
            f'<div class="price"><span style="text-decoration: line-through; color: #9ca3af; font-size: 16px; margin-right: 8px;">{old_price}</span>'
            f'{price} <span style="font-size: 13px; color: #16a34a;">({price_diff})</span></div>'
        )
    else:
        subject = f"[KleinanzeigenRadar] {raw_title} ({raw_price})"
        header_title = "KleinanzeigenRadar Treffer"
        price_block = f'<div class="price">{price}</div>'

    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8">
      <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f7f7f5; margin: 0; padding: 20px; }}
        .card {{ max-width: 580px; margin: 0 auto; background: #ffffff; border-radius: 12px; border: 1px solid #e5e7eb; overflow: hidden; }}
        .header {{ background: #86b817; color: #ffffff; padding: 18px 24px; font-size: 18px; font-weight: bold; }}
        .content {{ padding: 24px; color: #374151; }}
        .price {{ font-size: 22px; font-weight: bold; color: #111827; margin: 10px 0; }}
        .badge {{ display: inline-block; background: #f3f4f6; color: #4b5563; padding: 4px 10px; border-radius: 6px; font-size: 13px; margin-right: 6px; margin-bottom: 6px; }}
        .button {{ display: inline-block; background: #86b817; color: #ffffff !important; padding: 12px 24px; border-radius: 8px; text-decoration: none; font-weight: bold; margin-top: 18px; }}
        .img {{ max-width: 100%; height: auto; border-radius: 8px; margin-top: 14px; border: 1px solid #e5e7eb; }}
      </style>
    </head>
    <body>
      <div class="card">
        <div class="header">{header_title}</div>
        <div class="content">
          <span class="badge">Suche: {search_name}</span>
          <span class="badge">Fundgrund: {match_reason}</span>
          <h2 style="margin-top: 12px; margin-bottom: 6px; color: #111827;">{title}</h2>
          {price_block}
          <p style="margin: 6px 0;"><b>Standort:</b> {location} | <b>Versand:</b> {shipping}</p>
          {"<img class='img' src='" + thumbnail + "'>" if thumbnail else ""}
          <div style="text-align: center;">
            <a href="{url}" class="button">Anzeige ansehen</a>
          </div>
        </div>
      </div>
    </body>
    </html>
    """

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg.attach(MIMEText(html_content, "html"))

    try:
        ctx = ssl.create_default_context()
        if is_direct_ssl:
            server = smtplib.SMTP_SSL(host, port, timeout=12, context=ctx)
        else:
            server = smtplib.SMTP(host, port, timeout=12)
            if use_tls:
                server.starttls(context=ctx)

        if user and password:
            server.login(user, password)

        server.sendmail(from_addr, [to_addr], msg.as_string())
        server.quit()
        return True, ""
    except smtplib.SMTPAuthenticationError:
        err = "Authentifizierung fehlgeschlagen: Benutzername oder Passwort ist inkorrekt."
        logger.error(f"E-Mail-Fehler: {err}")
        return False, err
    except smtplib.SMTPServerDisconnected:
        err = f"Verbindung wurde vom Server '{host}:{port}' unerwartet geschlossen. Bei Port 465 muss SSL/TLS aktiviert sein."
        logger.error(f"E-Mail-Fehler: {err}")
        return False, err
    except (socket.timeout, TimeoutError):
        err = f"Zeitüberschreitung (Timeout) beim Verbindungsaufbau zu '{host}:{port}'."
        logger.error(f"E-Mail-Fehler: {err}")
        return False, err
    except Exception as e:
        err = f"SMTP-Fehler: {str(e)}"
        logger.error(f"Fehler beim Senden der E-Mail: {e}")
        return False, err

def send_email_notification(smtp_settings: Dict[str, Any], item: Dict[str, Any]) -> bool:
    """Sendet eine formatierte HTML-E-Mail über SMTP."""
    ok, _ = _send_mail_internal(smtp_settings, item)
    return ok

def test_email_connection(smtp_settings: Dict[str, Any]) -> Dict[str, Any]:
    """Testet die E-Mail-Einstellungen mit einer Test-Mail und detaillierter Fehlermeldung."""
    test_item = {
        "title": "Verbindungstest erfolgreich",
        "price": "0,00 €",
        "location": "Lokal",
        "shipping_possible": True,
        "search_name": "Test-Suchauftrag",
        "match_reason": "Testübertragung",
        "url": "https://www.kleinanzeigen.de"
    }

    ok, error_msg = _send_mail_internal(smtp_settings, test_item)
    if ok:
        to_addr = smtp_settings.get("email_to")
        return {"success": True, "message": f"Test-Mail erfolgreich an {to_addr} gesendet!"}
    else:
        return {"success": False, "message": f"Senden fehlgeschlagen: {error_msg}"}
