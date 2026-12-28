import re
import json
import hashlib
import logging
from typing import Dict, Any, List, Optional
import requests
from bs4 import BeautifulSoup

from app.scraper import BASE_URL, DEFAULT_HEADERS
from app.database import (
    get_settings,
    get_result_by_id,
    get_chat_messages,
    add_chat_message,
    update_chat_message_status,
    set_result_conversation_id,
    update_result_autopilot,
    update_result_negotiation,
    get_results_with_active_chat
)
from app.ai_engine import generate_negotiation_reply

logger = logging.getLogger("chat_sync")


def _build_ka_session(session_cookie: str) -> requests.Session:
    s = requests.Session()
    headers = dict(DEFAULT_HEADERS)
    headers["Cookie"] = session_cookie.strip()
    s.headers.update(headers)
    return s


def _extract_csrf_token(html: str) -> str:
    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    meta = soup.find("meta", attrs={"name": "_csrf"}) or soup.find("meta", attrs={"name": "csrf-token"})
    if meta and meta.get("content"):
        return meta["content"].strip()
    inp = soup.find("input", attrs={"name": "_csrf"})
    if inp and inp.get("value"):
        return inp["value"].strip()
    m = re.search(r'"csrfToken"\s*:\s*"([^"]+)"', html)
    if m:
        return m.group(1)
    return ""


def _make_msg_hash(sender: str, text: str, timestamp: str = "") -> str:
    raw = f"{sender}|{timestamp}|{text.strip()[:200]}"
    return hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:20]


def send_kleinanzeigen_message(
    ad_url: str,
    kleinanzeigen_id: str,
    message_text: str,
    session_cookie: str,
    conversation_id: str = "",
    contact_name: str = ""
) -> Dict[str, Any]:
    """
    Sendet eine Nachricht an den Verkäufer auf Kleinanzeigen über das hinterlegte Session-Cookie.
    Unterstützt sowohl die Erstnachricht an ein Inserat als auch Antworten in einer bestehenden Unterhaltung.
    """
    if not session_cookie or not session_cookie.strip():
        return {
            "success": False,
            "requires_cookie": True,
            "error": "Kein Kleinanzeigen Session-Cookie in den Einstellungen hinterlegt."
        }
    if not message_text or not message_text.strip():
        return {"success": False, "error": "Nachrichtentext darf nicht leer sein."}

    session = _build_ka_session(session_cookie)
    clean_text = message_text.strip()

    try:
        # 1. CSRF-Token und Session-Validität über Inserats- oder Nachrichten-Seite prüfen
        probe_url = f"{BASE_URL}/m-nachrichten.html" if conversation_id else (ad_url or f"{BASE_URL}/m-nachrichten.html")
        probe_resp = session.get(probe_url, timeout=12, allow_redirects=True)
        if probe_resp.status_code in (401, 403) or "m-einloggen.html" in (probe_resp.url or "").lower():
            return {
                "success": False,
                "session_expired": True,
                "error": "Kleinanzeigen-Session ist abgelaufen. Bitte Session-Cookie in den Einstellungen erneuern."
            }

        csrf_token = _extract_csrf_token(probe_resp.text)
        post_headers = {
            **DEFAULT_HEADERS,
            "Cookie": session_cookie.strip(),
            "Accept": "application/json, text/plain, */*",
            "Origin": BASE_URL,
            "Referer": probe_url,
            "X-Requested-With": "XMLHttpRequest",
        }
        if csrf_token:
            post_headers["X-CSRF-TOKEN"] = csrf_token

        # 2. Bestehende Konversation beantworten
        if conversation_id:
            reply_url = f"{BASE_URL}/m-nachrichten-nachricht-senden.json"
            payload = {
                "conversationId": conversation_id,
                "message": clean_text
            }
            if csrf_token:
                payload["_csrf"] = csrf_token
            resp = session.post(reply_url, data=payload, headers=post_headers, timeout=12)
            if resp.status_code in (200, 201):
                conv_id = conversation_id
                try:
                    j = resp.json()
                    conv_id = str(j.get("conversationId") or conv_id)
                except Exception:
                    pass
                return {
                    "success": True,
                    "conversation_id": conv_id,
                    "external_message_id": _make_msg_hash("me", clean_text)
                }
            if resp.status_code in (401, 403):
                return {
                    "success": False,
                    "session_expired": True,
                    "error": f"Senden abgelehnt (HTTP {resp.status_code}). Session-Cookie evtl. abgelaufen."
                }
            return {
                "success": False,
                "error": f"Kleinanzeigen antwortete mit HTTP {resp.status_code}."
            }

        # 3. Erstnachricht an ein Inserat senden
        ad_id_clean = re.sub(r"\D+", "", str(kleinanzeigen_id or ""))
        if not ad_id_clean and ad_url:
            m = re.search(r"/(\d+)(?:-\d+-\d+)?/?$", ad_url)
            if m:
                ad_id_clean = m.group(1)
        if not ad_id_clean:
            return {"success": False, "error": "Konnte Kleinanzeigen-Anzeigen-ID nicht ermitteln."}

        send_url = f"{BASE_URL}/s-anbieter-kontaktieren.json"
        payload = {
            "adId": ad_id_clean,
            "message": clean_text,
            "contactName": contact_name or "Interessent"
        }
        if csrf_token:
            payload["_csrf"] = csrf_token

        resp = session.post(send_url, data=payload, headers=post_headers, timeout=12)
        if resp.status_code in (200, 201):
            conv_id = ""
            try:
                j = resp.json()
                conv_id = str(j.get("conversationId") or j.get("id") or "")
            except Exception:
                pass
            return {
                "success": True,
                "conversation_id": conv_id,
                "external_message_id": _make_msg_hash("me", clean_text)
            }
        if resp.status_code in (401, 403):
            return {
                "success": False,
                "session_expired": True,
                "error": f"Senden abgelehnt (HTTP {resp.status_code}). Bitte Session-Cookie prüfen."
            }
        return {"success": False, "error": f"Kleinanzeigen antwortete mit HTTP {resp.status_code}."}

    except Exception as e:
        logger.warning(f"Fehler beim Senden einer Kleinanzeigen-Nachricht: {e}")
        return {"success": False, "error": f"Netzwerkfehler: {e}"}


def sync_kleinanzeigen_chat(result: Dict[str, Any], session_cookie: str) -> Dict[str, Any]:
    """
    Synchronisiert den Nachrichtenverlauf eines Kleinanzeigen-Inserats aus dem Posteingang
    (/m-nachrichten.html) in die lokale chat_messages-Tabelle.
    """
    if result.get("platform", "kleinanzeigen") != "kleinanzeigen":
        return {"success": False, "error": "Direkter Chat-Sync ist nur für Kleinanzeigen verfügbar."}

    if not session_cookie or not session_cookie.strip():
        return {
            "success": False,
            "requires_cookie": True,
            "error": "Kein Kleinanzeigen Session-Cookie in den Einstellungen hinterlegt."
        }

    session = _build_ka_session(session_cookie)
    result_id = result["id"]
    ad_id = re.sub(r"\D+", "", str(result.get("kleinanzeigen_id") or ""))
    conv_id = (result.get("kleinanzeigen_conversation_id") or "").strip()

    try:
        inbox_url = f"{BASE_URL}/m-nachrichten.html"
        resp = session.get(inbox_url, timeout=12, allow_redirects=True)
        if resp.status_code in (401, 403) or "m-einloggen.html" in (resp.url or "").lower():
            return {
                "success": False,
                "session_expired": True,
                "error": "Kleinanzeigen-Session ist abgelaufen. Bitte Session-Cookie erneuern."
            }
        if resp.status_code != 200:
            return {"success": False, "error": f"Posteingang nicht erreichbar (HTTP {resp.status_code})."}

        # Konversation im JSON-State oder HTML suchen
        new_seller_messages: List[str] = []
        synced_count = 0
        matched_conv_id = conv_id

        # Suche nach eingebettetem JSON / Konversationsdaten
        soup = BeautifulSoup(resp.text, "html.parser")
        conversations_data = []
        for sc in soup.find_all("script"):
            txt = sc.string or ""
            if "conversations" in txt and (ad_id in txt or (conv_id and conv_id in txt)):
                for m_json in re.finditer(r'\{[^{}]*"conversationId"\s*:\s*"([^"]+)"[^{}]*\}', txt):
                    try:
                        conversations_data.append(json.loads(m_json.group(0)))
                    except Exception:
                        pass

        for c in conversations_data:
            c_id = str(c.get("conversationId") or "")
            c_ad = str(c.get("adId") or "")
            if (conv_id and c_id == conv_id) or (ad_id and c_ad == ad_id):
                matched_conv_id = c_id
                break

        if matched_conv_id and matched_conv_id != conv_id:
            set_result_conversation_id(result_id, matched_conv_id)

        # Falls eine Konversations-ID vorliegt, Nachrichten dieser Unterhaltung abrufen
        if matched_conv_id:
            conv_url = f"{BASE_URL}/m-nachrichten-unterhaltung.json?conversationId={matched_conv_id}"
            c_resp = session.get(
                conv_url,
                headers={**DEFAULT_HEADERS, "Cookie": session_cookie.strip(), "Accept": "application/json"},
                timeout=12
            )
            if c_resp.status_code == 200:
                try:
                    c_data = c_resp.json()
                    raw_msgs = c_data.get("messages") or c_data.get("items") or []
                    for m in raw_msgs:
                        text = (m.get("text") or m.get("textShort") or m.get("body") or "").strip()
                        if not text:
                            continue
                        bound = str(m.get("boundness") or m.get("direction") or "").upper()
                        sender = "me" if bound in ("OUTBOUND", "SENT", "ME") else "seller"
                        ext_id = str(m.get("messageId") or m.get("id") or _make_msg_hash(sender, text, str(m.get("receivedDate") or "")))
                        inserted = add_chat_message(
                            result_id=result_id,
                            sender=sender,
                            text=text,
                            sent_status="synced",
                            external_message_id=ext_id
                        )
                        if inserted:
                            synced_count += 1
                            if sender == "seller":
                                new_seller_messages.append(text)
                except Exception as e_parse:
                    logger.debug(f"Konnte Konversations-JSON nicht parsen: {e_parse}")

        return {
            "success": True,
            "conversation_id": matched_conv_id,
            "synced_count": synced_count,
            "new_seller_messages": new_seller_messages
        }
    except Exception as e:
        logger.warning(f"Fehler beim Chat-Sync für Inserat {result_id}: {e}")
        return {"success": False, "error": f"Sync-Fehler: {e}"}


def run_autopilot_for_result(
    result_id: int,
    latest_seller_message: str,
    ai_settings: Optional[Dict[str, str]] = None
) -> Dict[str, Any]:
    """
    Führt einen automatisierten KI-Verhandlungsschritt für ein Inserat aus.
    Beachtet Sicherheitsgrenzen (max_messages, Abbruchkriterium, Bestätigungs-Toggle).
    """
    res = get_result_by_id(result_id)
    if not res or not res.get("autopilot_enabled"):
        return {"triggered": False, "reason": "Autopilot nicht aktiv"}

    messages = get_chat_messages(result_id)
    sent_by_me = [m for m in messages if m.get("sender") == "me" and m.get("sent_status") in ("sent", "synced")]
    max_msgs = int(res.get("autopilot_max_messages") or 5)
    if len(sent_by_me) >= max_msgs:
        update_result_autopilot(result_id, enabled=False, require_confirm=res.get("autopilot_require_confirm", True), max_messages=max_msgs)
        return {"triggered": False, "reason": f"Nachrichtenlimit ({max_msgs}) erreicht. Autopilot pausiert."}

    settings = ai_settings or get_settings()
    neg = res.get("negotiation") or {}
    chat_history = [
        {"sender": "user" if m["sender"] == "me" else "seller", "text": m["text"]}
        for m in messages
        if m["sender"] in ("me", "seller")
    ]

    reply_data = generate_negotiation_reply(
        title=res["title"],
        current_price=res.get("price_num"),
        description=res.get("description", ""),
        target_price=neg.get("target_price"),
        style=neg.get("style") or settings.get("ai_negotiation_style") or "freundlich",
        stop_condition=neg.get("stop_condition", ""),
        chat_history=chat_history,
        latest_seller_message=latest_seller_message,
        ai_settings=settings
    )

    reply_text = reply_data["reply_text"]

    # Bei Abbruchkriterium / Zielpreis erreicht Autopilot automatisch beenden
    if reply_data.get("should_stop"):
        update_result_autopilot(
            result_id,
            enabled=False,
            require_confirm=res.get("autopilot_require_confirm", True),
            max_messages=max_msgs
        )
        neg_updated = {
            **neg,
            "should_stop": True,
            "stop_reason": reply_data.get("stop_reason", ""),
            "target_reached": reply_data.get("target_reached", False),
            "last_suggestion": reply_text
        }
        update_result_negotiation(result_id, neg_updated)

    require_confirm = bool(res.get("autopilot_require_confirm", True))
    if require_confirm:
        msg_id = add_chat_message(
            result_id=result_id,
            sender="assistant_draft",
            text=reply_text,
            sent_status="draft"
        )
        return {
            "triggered": True,
            "mode": "draft",
            "message_id": msg_id,
            "reply_text": reply_text,
            "strategy": reply_data.get("strategy", ""),
            "should_stop": reply_data.get("should_stop", False)
        }

    # Vollautomatischer Versand
    ka_cookie = settings.get("kleinanzeigen_session_cookie", "")
    send_res = send_kleinanzeigen_message(
        ad_url=res.get("url", ""),
        kleinanzeigen_id=res.get("kleinanzeigen_id", ""),
        message_text=reply_text,
        session_cookie=ka_cookie,
        conversation_id=res.get("kleinanzeigen_conversation_id", "")
    )
    if send_res.get("success"):
        if send_res.get("conversation_id"):
            set_result_conversation_id(result_id, send_res["conversation_id"])
        msg_id = add_chat_message(
            result_id=result_id,
            sender="me",
            text=reply_text,
            sent_status="sent",
            external_message_id=send_res.get("external_message_id", "")
        )
        return {
            "triggered": True,
            "mode": "sent",
            "message_id": msg_id,
            "reply_text": reply_text,
            "strategy": reply_data.get("strategy", "")
        }

    # Fallback: als Entwurf speichern wenn Versand fehlschlägt
    msg_id = add_chat_message(
        result_id=result_id,
        sender="assistant_draft",
        text=reply_text,
        sent_status="failed"
    )
    return {
        "triggered": True,
        "mode": "failed",
        "message_id": msg_id,
        "error": send_res.get("error", "Senden fehlgeschlagen")
    }


def sync_all_active_chats() -> Dict[str, int]:
    """Periodischer Hintergrund-Sync aller aktiven Kleinanzeigen-Chats inkl. Autopilot-Auslösung."""
    settings = get_settings()
    ka_cookie = (settings.get("kleinanzeigen_session_cookie") or "").strip()
    if not ka_cookie:
        return {"checked": 0, "new_messages": 0, "autopilot_runs": 0}

    active = get_results_with_active_chat()
    new_msgs_total = 0
    autopilot_runs = 0
    for res in active:
        sync_res = sync_kleinanzeigen_chat(res, ka_cookie)
        if not sync_res.get("success"):
            if sync_res.get("session_expired"):
                logger.warning("Kleinanzeigen-Chat-Sync gestoppt: Session abgelaufen.")
                break
            continue
        seller_msgs = sync_res.get("new_seller_messages") or []
        new_msgs_total += len(seller_msgs)
        if seller_msgs and res.get("autopilot_enabled"):
            ap = run_autopilot_for_result(res["id"], seller_msgs[-1], ai_settings=settings)
            if ap.get("triggered"):
                autopilot_runs += 1

    return {"checked": len(active), "new_messages": new_msgs_total, "autopilot_runs": autopilot_runs}
