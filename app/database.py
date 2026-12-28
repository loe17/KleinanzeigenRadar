import sqlite3
import json
import re
from datetime import datetime
from typing import List, Dict, Any, Optional
from app.config import DB_PATH

def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn

def init_db():
    conn = get_db()
    cursor = conn.cursor()

    # WAL-Modus für bessere Parallelität zwischen Hintergrund-Wächter und Web-UI
    try:
        cursor.execute("PRAGMA journal_mode = WAL")
        cursor.execute("PRAGMA synchronous = NORMAL")
    except Exception:
        pass

    # Tabelle für Suchaufträge
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS searches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        query TEXT NOT NULL,
        keywords TEXT DEFAULT '',
        case_sensitive INTEGER DEFAULT 0,
        search_in_description INTEGER DEFAULT 1,
        ocr_images INTEGER DEFAULT 1,
        min_price REAL,
        max_price REAL,
        postal_code TEXT DEFAULT '',
        radius INTEGER DEFAULT 0,
        shipping_type TEXT DEFAULT 'all', -- 'all', 'shipping_only', 'pickup_only'
        notify_telegram INTEGER DEFAULT 1,
        notify_email INTEGER DEFAULT 1,
        is_active INTEGER DEFAULT 1,
        interval_minutes INTEGER DEFAULT 15,
        last_run TEXT,
        created_at TEXT NOT NULL,
        terms_json TEXT DEFAULT '[]',
        platform TEXT DEFAULT 'both',
        max_pages INTEGER DEFAULT 2,
        silent_initial_scan INTEGER DEFAULT 1,
        notify_price_drop INTEGER DEFAULT 1,
        exclude_wanted INTEGER DEFAULT 1,
        countries_json TEXT DEFAULT '["DE"]'
    );
    """)

    # Prüfen, ob Spalten in searches existieren (Migration)
    cursor.execute("PRAGMA table_info(searches)")
    columns = [row[1] for row in cursor.fetchall()]
    if "terms_json" not in columns:
        cursor.execute("ALTER TABLE searches ADD COLUMN terms_json TEXT DEFAULT '[]'")
    if "platform" not in columns:
        cursor.execute("ALTER TABLE searches ADD COLUMN platform TEXT DEFAULT 'both'")
    if "max_pages" not in columns:
        cursor.execute("ALTER TABLE searches ADD COLUMN max_pages INTEGER DEFAULT 2")
    if "silent_initial_scan" not in columns:
        cursor.execute("ALTER TABLE searches ADD COLUMN silent_initial_scan INTEGER DEFAULT 1")
    if "notify_price_drop" not in columns:
        cursor.execute("ALTER TABLE searches ADD COLUMN notify_price_drop INTEGER DEFAULT 1")
    if "exclude_wanted" not in columns:
        cursor.execute("ALTER TABLE searches ADD COLUMN exclude_wanted INTEGER DEFAULT 1")
    if "countries_json" not in columns:
        cursor.execute("""ALTER TABLE searches ADD COLUMN countries_json TEXT DEFAULT '["DE"]'""")

    # Tabelle für gefundene Inserate (UNIQUE pro Suchauftrag + Inserat-ID)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS results (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        search_id INTEGER NOT NULL,
        kleinanzeigen_id TEXT NOT NULL,
        title TEXT NOT NULL,
        price TEXT,
        price_num REAL,
        location TEXT,
        distance TEXT,
        shipping_possible INTEGER DEFAULT 0,
        url TEXT NOT NULL,
        thumbnail_url TEXT,
        images_json TEXT DEFAULT '[]',
        description TEXT,
        ocr_text TEXT DEFAULT '',
        match_reason TEXT,
        status TEXT DEFAULT 'new', -- 'new', 'starred', 'dismissed', 'read'
        notified_telegram INTEGER DEFAULT 0,
        notified_email INTEGER DEFAULT 0,
        found_at TEXT NOT NULL,
        price_history TEXT DEFAULT '[]',
        published_date TEXT DEFAULT '',
        platform TEXT DEFAULT 'kleinanzeigen',
        notes TEXT DEFAULT '',
        deal_score_json TEXT DEFAULT '{}',
        safety_score_json TEXT DEFAULT '{}',
        negotiation_json TEXT DEFAULT '{}',
        is_online INTEGER DEFAULT 1,
        is_reserved INTEGER DEFAULT 0,
        last_seen_at TEXT DEFAULT '',
        offline_detected_at TEXT DEFAULT '',
        UNIQUE(search_id, kleinanzeigen_id),
        FOREIGN KEY (search_id) REFERENCES searches(id) ON DELETE CASCADE
    );
    """)

    # Prüfen, ob Spalten in results existieren (Migration)
    cursor.execute("PRAGMA table_info(results)")
    res_columns = [row[1] for row in cursor.fetchall()]
    if "price_history" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN price_history TEXT DEFAULT '[]'")
    if "published_date" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN published_date TEXT DEFAULT ''")
    if "platform" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN platform TEXT DEFAULT 'kleinanzeigen'")
    if "notes" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN notes TEXT DEFAULT ''")
    if "deal_score_json" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN deal_score_json TEXT DEFAULT '{}'")
    if "safety_score_json" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN safety_score_json TEXT DEFAULT '{}'")
    if "negotiation_json" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN negotiation_json TEXT DEFAULT '{}'")
    if "is_online" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN is_online INTEGER DEFAULT 1")
    if "is_reserved" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN is_reserved INTEGER DEFAULT 0")
    if "last_seen_at" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN last_seen_at TEXT DEFAULT ''")
    if "offline_detected_at" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN offline_detected_at TEXT DEFAULT ''")
    if "categories_json" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN categories_json TEXT DEFAULT '[]'")
    if "details_json" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN details_json TEXT DEFAULT '{}'")
    if "features_json" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN features_json TEXT DEFAULT '[]'")
    if "seller_json" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN seller_json TEXT DEFAULT '{}'")
    if "views_count" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN views_count TEXT DEFAULT ''")
    if "negotiable" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN negotiable INTEGER DEFAULT 0")
    if "autopilot_enabled" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN autopilot_enabled INTEGER DEFAULT 0")
    if "autopilot_require_confirm" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN autopilot_require_confirm INTEGER DEFAULT 1")
    if "autopilot_max_messages" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN autopilot_max_messages INTEGER DEFAULT 5")
    if "kleinanzeigen_conversation_id" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN kleinanzeigen_conversation_id TEXT DEFAULT ''")
    if "country" not in res_columns:
        cursor.execute("ALTER TABLE results ADD COLUMN country TEXT DEFAULT 'DE'")

    # Migration: Globales UNIQUE auf kleinanzeigen_id -> UNIQUE(search_id, kleinanzeigen_id)
    table_sql_row = cursor.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='results'"
    ).fetchone()
    table_sql = (table_sql_row[0] if table_sql_row and table_sql_row[0] else "")
    if "kleinanzeigen_id TEXT UNIQUE" in table_sql and "UNIQUE(search_id, kleinanzeigen_id)" not in table_sql:
        cursor.execute("PRAGMA foreign_keys = OFF")
        cursor.execute("""
        CREATE TABLE results_migrated (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            search_id INTEGER NOT NULL,
            kleinanzeigen_id TEXT NOT NULL,
            title TEXT NOT NULL,
            price TEXT,
            price_num REAL,
            location TEXT,
            distance TEXT,
            shipping_possible INTEGER DEFAULT 0,
            url TEXT NOT NULL,
            thumbnail_url TEXT,
            images_json TEXT DEFAULT '[]',
            description TEXT,
            ocr_text TEXT DEFAULT '',
            match_reason TEXT,
            status TEXT DEFAULT 'new',
            notified_telegram INTEGER DEFAULT 0,
            notified_email INTEGER DEFAULT 0,
            found_at TEXT NOT NULL,
            price_history TEXT DEFAULT '[]',
            published_date TEXT DEFAULT '',
            platform TEXT DEFAULT 'kleinanzeigen',
            notes TEXT DEFAULT '',
            deal_score_json TEXT DEFAULT '{}',
            safety_score_json TEXT DEFAULT '{}',
            negotiation_json TEXT DEFAULT '{}',
            is_online INTEGER DEFAULT 1,
            is_reserved INTEGER DEFAULT 0,
            last_seen_at TEXT DEFAULT '',
            offline_detected_at TEXT DEFAULT '',
            UNIQUE(search_id, kleinanzeigen_id),
            FOREIGN KEY (search_id) REFERENCES searches(id) ON DELETE CASCADE
        );
        """)
        cursor.execute("""
        INSERT INTO results_migrated (
            id, search_id, kleinanzeigen_id, title, price, price_num,
            location, distance, shipping_possible, url, thumbnail_url,
            images_json, description, ocr_text, match_reason,
            status, notified_telegram, notified_email, found_at,
            price_history, published_date, platform, notes,
            deal_score_json, safety_score_json, negotiation_json,
            is_online, is_reserved, last_seen_at, offline_detected_at
        )
        SELECT
            id, search_id, kleinanzeigen_id, title, price, price_num,
            location, distance, shipping_possible, url, thumbnail_url,
            images_json, description, ocr_text, match_reason,
            status, notified_telegram, notified_email, found_at,
            COALESCE(price_history, '[]'), COALESCE(published_date, ''),
            COALESCE(platform, 'kleinanzeigen'), COALESCE(notes, ''),
            COALESCE(deal_score_json, '{}'), COALESCE(safety_score_json, '{}'),
            COALESCE(negotiation_json, '{}'),
            COALESCE(is_online, 1), COALESCE(is_reserved, 0),
            COALESCE(last_seen_at, found_at), COALESCE(offline_detected_at, '')
        FROM results;
        """)
        cursor.execute("DROP TABLE results")
        cursor.execute("ALTER TABLE results_migrated RENAME TO results")
        cursor.execute("PRAGMA foreign_keys = ON")

    # Indizes für schnelle Abfragen
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_results_search_status ON results(search_id, status, is_online)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_results_status_online ON results(status, is_online, id DESC)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_results_platform ON results(platform)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_results_last_seen ON results(search_id, is_online, last_seen_at)")

    # Tabelle für synchronisierte Chat-Nachrichten pro Inserat
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS chat_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        result_id INTEGER NOT NULL,
        external_message_id TEXT DEFAULT '',
        sender TEXT NOT NULL, -- 'me', 'seller', 'assistant_draft'
        text TEXT NOT NULL,
        sent_status TEXT DEFAULT 'sent', -- 'sent', 'draft', 'failed', 'synced'
        created_at TEXT NOT NULL,
        FOREIGN KEY (result_id) REFERENCES results(id) ON DELETE CASCADE
    );
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_chat_messages_result ON chat_messages(result_id, id ASC)")

    # Tabelle für globale Einstellungen
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS settings (
        key TEXT PRIMARY KEY,
        value TEXT
    );
    """)

    # Standard-Einstellungen eintragen falls noch nicht vorhanden
    defaults = {
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "email_smtp_host": "",
        "email_smtp_port": "587",
        "email_smtp_user": "",
        "email_smtp_password": "",
        "email_smtp_tls": "1",
        "email_from": "",
        "email_to": "",
        "global_interval_minutes": "15",
        "github_repo": "loe17/KleinanzeigenRadar",
        "ai_provider": "heuristic",
        "ai_api_key": "",
        "ai_model": "gemini-1.5-flash",
        "ai_ollama_url": "http://localhost:11434",
        "ai_negotiation_style": "freundlich",
        "ai_custom_instructions": "",
        "facebook_session_cookie": "",
        "kleinanzeigen_session_cookie": ""
    }

    for k, v in defaults.items():
        cursor.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

    # Migration: veralteter englischer Default-Wert 'friendly' -> 'freundlich'
    cursor.execute("UPDATE settings SET value = 'freundlich' WHERE key = 'ai_negotiation_style' AND value = 'friendly'")

    conn.commit()
    conn.close()

# --- Hilfsfunktionen für Einstellungen ---

def get_settings() -> Dict[str, str]:
    conn = get_db()
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    conn.close()
    return {row["key"]: row["value"] or "" for row in rows}

def get_setting(key: str, default: str = "") -> str:
    conn = get_db()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    if row and row["value"] is not None:
        return row["value"]
    return default

def save_settings(new_settings: Dict[str, str]):
    conn = get_db()
    for k, v in new_settings.items():
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (k, str(v)))
    conn.commit()
    conn.close()

# --- Hilfsfunktionen für Suchaufträge ---

def format_datetime_str(dt_str: Optional[str]) -> str:
    """Wandelt einen ISO-Zeitstempel in deutsches Datums- und Uhrzeitformat um."""
    if not dt_str:
        return ""
    try:
        dt = datetime.fromisoformat(dt_str)
        return dt.strftime("%d.%m.%Y, %H:%M Uhr")
    except Exception:
        return dt_str

def _enrich_search_dict(search_dict: Dict[str, Any]) -> Dict[str, Any]:
    """Erweitert den Suchauftrag um formatierte Zeitstempel und die Begriffsliste."""
    terms = []
    raw_terms_json = search_dict.get("terms_json")
    if raw_terms_json:
        try:
            terms = json.loads(raw_terms_json)
        except Exception:
            terms = []

    if not terms:
        # Falls terms_json noch leer ist, migrieren wir aus query und keywords
        query = (search_dict.get("query") or "").strip()
        if query:
            terms.append({"text": query, "type": "include"})
        keywords_str = (search_dict.get("keywords") or "").strip()
        if keywords_str:
            for kw in re.split(r"[,;\n]+", keywords_str):
                kw = kw.strip()
                if not kw:
                    continue
                if kw.startswith("-") or kw.startswith("!"):
                    terms.append({"text": kw[1:].strip(), "type": "exclude"})
                else:
                    terms.append({"text": kw, "type": "include"})

    search_dict["terms"] = terms
    raw_countries = search_dict.get("countries_json")
    countries = ["DE"]
    if raw_countries:
        try:
            parsed_c = json.loads(raw_countries)
            if isinstance(parsed_c, list) and parsed_c:
                countries = [str(c).strip().upper() for c in parsed_c if str(c).strip()] or ["DE"]
        except Exception:
            countries = ["DE"]
    search_dict["countries"] = countries
    search_dict["created_at_formatted"] = format_datetime_str(search_dict.get("created_at"))
    search_dict["last_run_formatted"] = format_datetime_str(search_dict.get("last_run")) or "Noch nie geprüft"
    return search_dict

def get_all_searches(active_only: bool = False) -> List[Dict[str, Any]]:
    conn = get_db()
    query = "SELECT * FROM searches"
    if active_only:
        query += " WHERE is_active = 1"
    query += " ORDER BY id DESC"
    rows = conn.execute(query).fetchall()
    conn.close()
    return [_enrich_search_dict(dict(row)) for row in rows]

def get_search(search_id: int) -> Optional[Dict[str, Any]]:
    conn = get_db()
    row = conn.execute("SELECT * FROM searches WHERE id = ?", (search_id,)).fetchone()
    conn.close()
    return _enrich_search_dict(dict(row)) if row else None

def create_search(data: Dict[str, Any]) -> int:
    conn = get_db()
    cursor = conn.cursor()
    now = datetime.now().isoformat()

    terms = data.get("terms") or []
    if terms:
        terms_json = json.dumps(terms, ensure_ascii=False)
        include_list = [t["text"].strip() for t in terms if t.get("type") == "include" and t.get("text", "").strip()]
        exclude_list = [f"-{t['text'].strip()}" for t in terms if t.get("type") == "exclude" and t.get("text", "").strip()]
        query_val = include_list[0] if include_list else (data.get("query") or "")
        keywords_val = ", ".join(include_list[1:] + exclude_list)
    else:
        query_val = data.get("query", "")
        keywords_val = data.get("keywords", "")
        terms_list = []
        if query_val:
            terms_list.append({"text": query_val.strip(), "type": "include"})
        if keywords_val:
            for kw in re.split(r"[,;\n]+", keywords_val):
                kw = kw.strip()
                if not kw:
                    continue
                if kw.startswith("-") or kw.startswith("!"):
                    terms_list.append({"text": kw[1:].strip(), "type": "exclude"})
                else:
                    terms_list.append({"text": kw, "type": "include"})
        terms_json = json.dumps(terms_list, ensure_ascii=False)

    raw_countries = data.get("countries") or ["DE"]
    if isinstance(raw_countries, str):
        raw_countries = [raw_countries]
    countries_clean = [str(c).strip().upper() for c in raw_countries if str(c).strip()] or ["DE"]
    countries_json = json.dumps(list(dict.fromkeys(countries_clean)), ensure_ascii=False)

    cursor.execute("""
    INSERT INTO searches (
        name, query, keywords, terms_json, case_sensitive, search_in_description,
        ocr_images, min_price, max_price, postal_code, radius,
        shipping_type, notify_telegram, notify_email, is_active,
        interval_minutes, created_at, platform, max_pages,
        silent_initial_scan, notify_price_drop, exclude_wanted, countries_json
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        data.get("name"),
        query_val,
        keywords_val,
        terms_json,
        1 if data.get("case_sensitive") else 0,
        1 if data.get("search_in_description", True) else 0,
        1 if data.get("ocr_images", True) else 0,
        data.get("min_price"),
        data.get("max_price"),
        data.get("postal_code", ""),
        data.get("radius", 0),
        data.get("shipping_type", "all"),
        1 if data.get("notify_telegram", True) else 0,
        1 if data.get("notify_email", True) else 0,
        1 if data.get("is_active", True) else 0,
        data.get("interval_minutes", 15),
        now,
        data.get("platform", "both"),
        max(1, min(10, int(data.get("max_pages") or 2))),
        1 if data.get("silent_initial_scan", True) else 0,
        1 if data.get("notify_price_drop", True) else 0,
        1 if data.get("exclude_wanted", True) else 0,
        countries_json
    ))
    search_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return search_id

def update_search(search_id: int, data: Dict[str, Any]):
    conn = get_db()
    cursor = conn.cursor()

    terms = data.get("terms") or []
    if terms:
        terms_json = json.dumps(terms, ensure_ascii=False)
        include_list = [t["text"].strip() for t in terms if t.get("type") == "include" and t.get("text", "").strip()]
        exclude_list = [f"-{t['text'].strip()}" for t in terms if t.get("type") == "exclude" and t.get("text", "").strip()]
        query_val = include_list[0] if include_list else (data.get("query") or "")
        keywords_val = ", ".join(include_list[1:] + exclude_list)
    else:
        query_val = data.get("query", "")
        keywords_val = data.get("keywords", "")
        terms_list = []
        if query_val:
            terms_list.append({"text": query_val.strip(), "type": "include"})
        if keywords_val:
            for kw in re.split(r"[,;\n]+", keywords_val):
                kw = kw.strip()
                if not kw:
                    continue
                if kw.startswith("-") or kw.startswith("!"):
                    terms_list.append({"text": kw[1:].strip(), "type": "exclude"})
                else:
                    terms_list.append({"text": kw, "type": "include"})
        terms_json = json.dumps(terms_list, ensure_ascii=False)

    raw_countries = data.get("countries") or ["DE"]
    if isinstance(raw_countries, str):
        raw_countries = [raw_countries]
    countries_clean = [str(c).strip().upper() for c in raw_countries if str(c).strip()] or ["DE"]
    countries_json = json.dumps(list(dict.fromkeys(countries_clean)), ensure_ascii=False)

    cursor.execute("""
    UPDATE searches SET
        name = ?,
        query = ?,
        keywords = ?,
        terms_json = ?,
        case_sensitive = ?,
        search_in_description = ?,
        ocr_images = ?,
        min_price = ?,
        max_price = ?,
        postal_code = ?,
        radius = ?,
        shipping_type = ?,
        notify_telegram = ?,
        notify_email = ?,
        is_active = ?,
        interval_minutes = ?,
        platform = ?,
        max_pages = ?,
        silent_initial_scan = ?,
        notify_price_drop = ?,
        exclude_wanted = ?,
        countries_json = ?
    WHERE id = ?
    """, (
        data.get("name"),
        query_val,
        keywords_val,
        terms_json,
        1 if data.get("case_sensitive") else 0,
        1 if data.get("search_in_description", True) else 0,
        1 if data.get("ocr_images", True) else 0,
        data.get("min_price"),
        data.get("max_price"),
        data.get("postal_code", ""),
        data.get("radius", 0),
        data.get("shipping_type", "all"),
        1 if data.get("notify_telegram", True) else 0,
        1 if data.get("notify_email", True) else 0,
        1 if data.get("is_active", True) else 0,
        data.get("interval_minutes", 15),
        data.get("platform", "both"),
        max(1, min(10, int(data.get("max_pages") or 2))),
        1 if data.get("silent_initial_scan", True) else 0,
        1 if data.get("notify_price_drop", True) else 0,
        1 if data.get("exclude_wanted", True) else 0,
        countries_json,
        search_id
    ))
    conn.commit()
    conn.close()

def delete_search(search_id: int):
    conn = get_db()
    conn.execute("DELETE FROM results WHERE search_id = ?", (search_id,))
    conn.execute("DELETE FROM searches WHERE id = ?", (search_id,))
    conn.commit()
    conn.close()

def update_search_last_run(search_id: int):
    conn = get_db()
    now = datetime.now().isoformat()
    conn.execute("UPDATE searches SET last_run = ? WHERE id = ?", (now, search_id))
    conn.commit()
    conn.close()

def format_relative_time(date_str: Optional[str]) -> str:
    """Berechnet eine lesbare Zeitspanne wie 'vor 5 Min.', 'vor 2 Std.', 'vor 3 Tagen'."""
    if not date_str:
        return ""
    clean_str = date_str.strip()
    if "Heute" in clean_str or "Gestern" in clean_str:
        return clean_str
    try:
        dt = datetime.fromisoformat(clean_str)
    except Exception:
        try:
            dt = datetime.strptime(clean_str, "%d.%m.%Y")
        except Exception:
            return clean_str

    now = datetime.now()
    diff = now - dt
    seconds = diff.total_seconds()
    if seconds < 0:
        return "gerade eben"
    minutes = int(seconds // 60)
    hours = int(minutes // 60)
    days = int(hours // 24)

    if minutes < 2:
        return "gerade eben"
    elif minutes < 60:
        return f"vor {minutes} Min."
    elif hours < 24:
        return f"vor {hours} Std."
    elif days == 1:
        return "Gestern"
    elif days < 30:
        return f"vor {days} Tagen"
    else:
        return dt.strftime("%d.%m.%Y")

def save_result_with_meta(result_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Speichert ein Inserat oder aktualisiert ein bestehendes (inkl. Preisverlauf & Online-Status).
    Gibt Metadaten zurück: {id, is_new, price_dropped, old_price, new_price, price_diff, status}.
    """
    conn = get_db()
    cursor = conn.cursor()
    now_iso = datetime.now().isoformat()
    now_fmt = datetime.now().strftime("%d.%m.%Y %H:%M")

    # Prüfen, ob Inserat für diesen Suchauftrag schon existiert
    cursor.execute("""
        SELECT id, price, price_num, price_history, published_date, description,
               images_json, status, is_online, is_reserved
        FROM results
        WHERE search_id = ? AND kleinanzeigen_id = ?
    """, (result_data["search_id"], result_data["kleinanzeigen_id"]))
    existing = cursor.fetchone()

    if existing:
        res_id = existing["id"]
        old_price = existing["price"]
        old_price_num = existing["price_num"]
        old_history_raw = existing["price_history"]
        new_price = result_data.get("price", "")
        new_price_num = result_data.get("price_num")
        is_reserved = 1 if result_data.get("is_reserved") else 0

        price_dropped = False
        price_diff_str = ""

        # Online-Status & last_seen_at immer auffrischen
        cursor.execute("""
            UPDATE results
            SET is_online = 1, is_reserved = ?, last_seen_at = ?, offline_detected_at = ''
            WHERE id = ?
        """, (is_reserved, now_iso, res_id))

        # Prüfen, ob sich der Preis geändert hat
        if new_price_num is not None and old_price_num is not None and abs(new_price_num - old_price_num) > 0.01:
            try:
                history = json.loads(old_history_raw) if old_history_raw else []
            except Exception:
                history = []
            if not history and old_price:
                history.append({
                    "date": existing["published_date"] or now_fmt,
                    "price": old_price_num,
                    "price_text": old_price
                })
            history.append({
                "date": now_fmt,
                "price": new_price_num,
                "price_text": new_price
            })
            cursor.execute("""
                UPDATE results
                SET price = ?, price_num = ?, price_history = ?
                WHERE id = ?
            """, (new_price, new_price_num, json.dumps(history, ensure_ascii=False), res_id))

            if new_price_num < old_price_num:
                price_dropped = True
                diff = old_price_num - new_price_num
                pct = int(round((diff / old_price_num) * 100)) if old_price_num > 0 else 0
                price_diff_str = f"-{diff:.0f} € (-{pct}%)"

        # Beschreibung oder Bilder nachpflegen falls besser/vollständiger
        new_desc = result_data.get("description") or ""
        if new_desc and (not existing["description"] or len(new_desc) > len(existing["description"])):
            cursor.execute("UPDATE results SET description = ? WHERE id = ?", (new_desc, res_id))

        new_imgs = result_data.get("images") or []
        try:
            old_imgs = json.loads(existing["images_json"] or "[]")
        except Exception:
            old_imgs = []
        if len(new_imgs) > len(old_imgs):
            cursor.execute("UPDATE results SET images_json = ? WHERE id = ?", (json.dumps(new_imgs), res_id))

        conn.commit()
        conn.close()
        return {
            "id": res_id,
            "is_new": False,
            "price_dropped": price_dropped,
            "old_price": old_price,
            "new_price": new_price,
            "price_diff": price_diff_str,
            "status": existing["status"]
        }

    # Neues Inserat anlegen
    initial_history = []
    if result_data.get("price_num") is not None:
        initial_history.append({
            "date": now_fmt,
            "price": result_data["price_num"],
            "price_text": result_data.get("price", "")
        })

    try:
        cursor.execute("""
        INSERT INTO results (
            search_id, kleinanzeigen_id, title, price, price_num,
            location, distance, shipping_possible, url, thumbnail_url,
            images_json, description, ocr_text, match_reason,
            status, notified_telegram, notified_email, found_at,
            published_date, price_history, platform, notes,
            deal_score_json, safety_score_json, negotiation_json,
            is_online, is_reserved, last_seen_at, offline_detected_at, country
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            result_data["search_id"],
            result_data["kleinanzeigen_id"],
            result_data["title"],
            result_data.get("price", ""),
            result_data.get("price_num"),
            result_data.get("location", ""),
            result_data.get("distance", ""),
            1 if result_data.get("shipping_possible") else 0,
            result_data["url"],
            result_data.get("thumbnail_url", ""),
            json.dumps(result_data.get("images", [])),
            result_data.get("description", ""),
            result_data.get("ocr_text", ""),
            result_data.get("match_reason", ""),
            result_data.get("status", "new"),
            1 if result_data.get("notified_telegram") else 0,
            1 if result_data.get("notified_email") else 0,
            now_iso,
            result_data.get("published_date", ""),
            json.dumps(initial_history, ensure_ascii=False),
            result_data.get("platform", "kleinanzeigen"),
            result_data.get("notes", ""),
            json.dumps(result_data.get("deal_score") or {}, ensure_ascii=False),
            json.dumps(result_data.get("safety_score") or {}, ensure_ascii=False),
            json.dumps(result_data.get("negotiation") or {}, ensure_ascii=False),
            1,
            1 if result_data.get("is_reserved") else 0,
            now_iso,
            "",
            (result_data.get("country") or "DE").upper()
        ))
        res_id = cursor.lastrowid
        conn.commit()
        return {
            "id": res_id,
            "is_new": True,
            "price_dropped": False,
            "old_price": "",
            "new_price": result_data.get("price", ""),
            "price_diff": "",
            "status": result_data.get("status", "new")
        }
    except sqlite3.IntegrityError:
        return {
            "id": None,
            "is_new": False,
            "price_dropped": False,
            "old_price": "",
            "new_price": "",
            "price_diff": "",
            "status": "new"
        }
    finally:
        conn.close()


def save_result(result_data: Dict[str, Any]) -> Optional[int]:
    """Kompatibilitäts-Wrapper: gibt die ID bei neuem Inserat oder None bei Duplikat zurück."""
    meta = save_result_with_meta(result_data)
    return meta["id"] if meta["is_new"] else None


def mark_result_notified(result_id: int, telegram: bool = False, email: bool = False):
    """Markiert ein Inserat als per Telegram und/oder E-Mail benachrichtigt."""
    if not telegram and not email:
        return
    conn = get_db()
    if telegram and email:
        conn.execute("UPDATE results SET notified_telegram = 1, notified_email = 1 WHERE id = ?", (result_id,))
    elif telegram:
        conn.execute("UPDATE results SET notified_telegram = 1 WHERE id = ?", (result_id,))
    elif email:
        conn.execute("UPDATE results SET notified_email = 1 WHERE id = ?", (result_id,))
    conn.commit()
    conn.close()


def get_liveness_candidates(search_id: int, seen_ad_ids: List[str], limit: int = 40) -> List[Dict[str, Any]]:
    """
    Liefert online gespeicherte Inserate eines Suchauftrags, die im letzten Suchlauf
    nicht mehr unter den Ergebnissen waren und daher auf Verfügbarkeit geprüft werden sollten.
    Priorisiert ungesehene ('new') Inserate zuerst.
    """
    conn = get_db()
    seen_set = set(str(x) for x in (seen_ad_ids or []))
    rows = conn.execute("""
        SELECT id, kleinanzeigen_id, url, platform, status, title, last_seen_at
        FROM results
        WHERE search_id = ?
          AND is_online = 1
          AND status != 'dismissed'
        ORDER BY
          CASE status WHEN 'new' THEN 0 WHEN 'starred' THEN 1 ELSE 2 END,
          COALESCE(last_seen_at, found_at) ASC
    """, (search_id,)).fetchall()
    conn.close()

    candidates = []
    for row in rows:
        d = dict(row)
        if str(d["kleinanzeigen_id"]) not in seen_set:
            candidates.append(d)
            if len(candidates) >= limit:
                break
    return candidates


def mark_result_offline(result_id: int):
    """Markiert ein Inserat als nicht mehr online (gelöscht / deaktiviert)."""
    conn = get_db()
    now_iso = datetime.now().isoformat()
    conn.execute("""
        UPDATE results
        SET is_online = 0, offline_detected_at = ?
        WHERE id = ?
    """, (now_iso, result_id))
    conn.commit()
    conn.close()


def mark_result_online(result_id: int, is_reserved: bool = False):
    """Bestätigt ein Inserat als weiterhin online (optional als reserviert)."""
    conn = get_db()
    now_iso = datetime.now().isoformat()
    conn.execute("""
        UPDATE results
        SET is_online = 1, is_reserved = ?, last_seen_at = ?, offline_detected_at = ''
        WHERE id = ?
    """, (1 if is_reserved else 0, now_iso, result_id))
    conn.commit()
    conn.close()

def update_result_details(result_id: int, description: str, images: List[str], ocr_text: Optional[str] = None):
    conn = get_db()
    images_json = json.dumps(images or [])
    if ocr_text:
        conn.execute("UPDATE results SET description = ?, images_json = ?, ocr_text = ? WHERE id = ?", (description, images_json, ocr_text, result_id))
    else:
        conn.execute("UPDATE results SET description = ?, images_json = ? WHERE id = ?", (description, images_json, result_id))
    conn.commit()
    conn.close()


def update_result_rich_details(
    result_id: int,
    description: Optional[str] = None,
    images: Optional[List[str]] = None,
    categories: Optional[List[str]] = None,
    details: Optional[Dict[str, str]] = None,
    features: Optional[List[str]] = None,
    seller: Optional[Dict[str, Any]] = None,
    views_count: Optional[str] = None,
    negotiable: Optional[bool] = None
):
    """Aktualisiert erweiterte Inseratsdetails (Verkäufer, Attribute, Kategorien, Features, Aufrufe)."""
    conn = get_db()
    sets = []
    params = []
    if description is not None:
        sets.append("description = ?")
        params.append(description)
    if images is not None:
        sets.append("images_json = ?")
        params.append(json.dumps(images, ensure_ascii=False))
    if categories is not None:
        sets.append("categories_json = ?")
        params.append(json.dumps(categories, ensure_ascii=False))
    if details is not None:
        sets.append("details_json = ?")
        params.append(json.dumps(details, ensure_ascii=False))
    if features is not None:
        sets.append("features_json = ?")
        params.append(json.dumps(features, ensure_ascii=False))
    if seller is not None:
        sets.append("seller_json = ?")
        params.append(json.dumps(seller, ensure_ascii=False))
    if views_count is not None:
        sets.append("views_count = ?")
        params.append(str(views_count))
    if negotiable is not None:
        sets.append("negotiable = ?")
        params.append(1 if negotiable else 0)
    if sets:
        params.append(result_id)
        conn.execute(f"UPDATE results SET {', '.join(sets)} WHERE id = ?", params)
        conn.commit()
    conn.close()


# --- Chat-Nachrichten & KI-Autopilot ---

def get_chat_messages(result_id: int) -> List[Dict[str, Any]]:
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM chat_messages WHERE result_id = ? ORDER BY id ASC",
        (result_id,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_chat_message(
    result_id: int,
    sender: str,
    text: str,
    sent_status: str = "sent",
    external_message_id: str = ""
) -> Optional[int]:
    """Speichert eine Chat-Nachricht (verhindert Duplikate anhand external_message_id)."""
    conn = get_db()
    cursor = conn.cursor()
    if external_message_id:
        dup = cursor.execute(
            "SELECT id FROM chat_messages WHERE result_id = ? AND external_message_id = ?",
            (result_id, external_message_id)
        ).fetchone()
        if dup:
            conn.close()
            return None
    now_iso = datetime.now().isoformat()
    cursor.execute("""
        INSERT INTO chat_messages (result_id, external_message_id, sender, text, sent_status, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (result_id, external_message_id or "", sender, text, sent_status, now_iso))
    msg_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return msg_id


def update_chat_message_status(message_id: int, sent_status: str, external_message_id: str = ""):
    conn = get_db()
    if external_message_id:
        conn.execute(
            "UPDATE chat_messages SET sent_status = ?, external_message_id = ? WHERE id = ?",
            (sent_status, external_message_id, message_id)
        )
    else:
        conn.execute("UPDATE chat_messages SET sent_status = ? WHERE id = ?", (sent_status, message_id))
    conn.commit()
    conn.close()


def update_result_autopilot(
    result_id: int,
    enabled: bool,
    require_confirm: bool = True,
    max_messages: int = 5,
    conversation_id: Optional[str] = None
):
    conn = get_db()
    if conversation_id is not None:
        conn.execute("""
            UPDATE results
            SET autopilot_enabled = ?, autopilot_require_confirm = ?, autopilot_max_messages = ?,
                kleinanzeigen_conversation_id = ?
            WHERE id = ?
        """, (1 if enabled else 0, 1 if require_confirm else 0, max(1, min(20, int(max_messages or 5))), conversation_id, result_id))
    else:
        conn.execute("""
            UPDATE results
            SET autopilot_enabled = ?, autopilot_require_confirm = ?, autopilot_max_messages = ?
            WHERE id = ?
        """, (1 if enabled else 0, 1 if require_confirm else 0, max(1, min(20, int(max_messages or 5))), result_id))
    conn.commit()
    conn.close()


def set_result_conversation_id(result_id: int, conversation_id: str):
    conn = get_db()
    conn.execute("UPDATE results SET kleinanzeigen_conversation_id = ? WHERE id = ?", (conversation_id or "", result_id))
    conn.commit()
    conn.close()


def get_results_with_active_chat() -> List[Dict[str, Any]]:
    """Liefert Inserate mit aktivem Chat-Verlauf oder aktiviertem KI-Autopilot für periodischen Sync."""
    conn = get_db()
    rows = conn.execute("""
        SELECT r.* FROM results r
        WHERE r.platform = 'kleinanzeigen'
          AND r.status != 'dismissed'
          AND (
              (r.kleinanzeigen_conversation_id IS NOT NULL AND r.kleinanzeigen_conversation_id != '')
              OR r.autopilot_enabled = 1
          )
        ORDER BY r.id DESC
        LIMIT 30
    """).fetchall()
    conn.close()
    return [dict(row) for row in rows]

def update_result_notes(result_id: int, notes: str):
    conn = get_db()
    conn.execute("UPDATE results SET notes = ? WHERE id = ?", (notes or "", result_id))
    conn.commit()
    conn.close()

def update_result_deal_score(result_id: int, deal_score: Dict[str, Any]):
    conn = get_db()
    conn.execute("UPDATE results SET deal_score_json = ? WHERE id = ?", (json.dumps(deal_score, ensure_ascii=False), result_id))
    conn.commit()
    conn.close()

def update_result_safety_score(result_id: int, safety_score: Dict[str, Any]):
    conn = get_db()
    conn.execute("UPDATE results SET safety_score_json = ? WHERE id = ?", (json.dumps(safety_score, ensure_ascii=False), result_id))
    conn.commit()
    conn.close()

def update_result_negotiation(result_id: int, negotiation: Dict[str, Any]):
    conn = get_db()
    conn.execute("UPDATE results SET negotiation_json = ? WHERE id = ?", (json.dumps(negotiation, ensure_ascii=False), result_id))
    conn.commit()
    conn.close()

def get_result_by_id(result_id: int) -> Optional[Dict[str, Any]]:
    conn = get_db()
    row = conn.execute("SELECT r.*, s.name as search_name FROM results r LEFT JOIN searches s ON r.search_id = s.id WHERE r.id = ?", (result_id,)).fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    try:
        d["images"] = json.loads(d.get("images_json") or "[]")
    except Exception:
        d["images"] = []
    try:
        d["price_history"] = json.loads(d.get("price_history") or "[]")
    except Exception:
        d["price_history"] = []
    try:
        d["deal_score"] = json.loads(d.get("deal_score_json") or "{}")
    except Exception:
        d["deal_score"] = {}
    try:
        d["safety_score"] = json.loads(d.get("safety_score_json") or "{}")
    except Exception:
        d["safety_score"] = {}
    try:
        d["negotiation"] = json.loads(d.get("negotiation_json") or "{}")
    except Exception:
        d["negotiation"] = {}
    d["notes"] = d.get("notes") or ""
    d["platform"] = d.get("platform") or "kleinanzeigen"
    d["country"] = (d.get("country") or "DE").upper()
    d["is_online"] = bool(d.get("is_online", 1))
    d["is_reserved"] = bool(d.get("is_reserved", 0))
    d["negotiable"] = bool(d.get("negotiable", 0))
    d["views_count"] = d.get("views_count") or ""
    d["autopilot_enabled"] = bool(d.get("autopilot_enabled", 0))
    d["autopilot_require_confirm"] = bool(d.get("autopilot_require_confirm", 1))
    d["autopilot_max_messages"] = int(d.get("autopilot_max_messages") or 5)
    d["kleinanzeigen_conversation_id"] = d.get("kleinanzeigen_conversation_id") or ""
    for jkey, outkey, fallback in (
        ("categories_json", "categories", []),
        ("details_json", "details", {}),
        ("features_json", "features", []),
        ("seller_json", "seller", {}),
    ):
        try:
            d[outkey] = json.loads(d.get(jkey) or json.dumps(fallback))
        except Exception:
            d[outkey] = fallback
    return d

def get_results(
    search_id: Optional[int] = None,
    status: Optional[str] = None,
    shipping_filter: Optional[str] = None,
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
    search_term: Optional[str] = None,
    sort_by: str = "newest",
    limit: int = 150,
    platform_filter: Optional[str] = None,
    offset: int = 0,
    include_offline: bool = False
) -> List[Dict[str, Any]]:
    conn = get_db()
    query = """
    SELECT r.*, s.name as search_name 
    FROM results r
    LEFT JOIN searches s ON r.search_id = s.id
    WHERE 1=1
    """
    params = []

    if search_id:
        query += " AND r.search_id = ?"
        params.append(search_id)

    if status == "dismissed":
        query += " AND r.status = 'dismissed'"
    elif status == "new":
        query += " AND r.status = 'new'"
        if not search_id:
            query += " AND (s.is_active = 1 OR s.id IS NULL)"
        if not include_offline:
            query += " AND r.is_online = 1"
    elif status == "starred":
        query += " AND r.status = 'starred'"
    elif status and status != "all":
        query += " AND r.status = ?"
        params.append(status)
        if not include_offline:
            query += " AND r.is_online = 1"
    else:
        # Standardansicht ('all' oder None): Ignorierte/archivierte ausblenden;
        # in der Gesamtübersicht (ohne search_id) nur aktive Suchaufträge anzeigen;
        # Offline-Anzeigen nur behalten, wenn gemerkt (starred) oder mit Notiz versehen.
        query += " AND r.status != 'dismissed'"
        if not search_id:
            query += " AND (s.is_active = 1 OR s.id IS NULL)"
        if not include_offline:
            query += " AND (r.is_online = 1 OR r.status = 'starred' OR (r.notes IS NOT NULL AND TRIM(r.notes) != ''))"

    if shipping_filter == "shipping_only":
        query += " AND r.shipping_possible = 1"
    elif shipping_filter == "pickup_only":
        query += " AND r.shipping_possible = 0"

    if platform_filter and platform_filter != "all":
        query += " AND r.platform = ?"
        params.append(platform_filter)

    if min_price is not None:
        query += " AND r.price_num >= ?"
        params.append(min_price)

    if max_price is not None:
        query += " AND r.price_num <= ?"
        params.append(max_price)

    if search_term:
        query += " AND (r.title LIKE ? OR r.description LIKE ? OR r.ocr_text LIKE ? OR r.notes LIKE ?)"
        like_term = f"%{search_term}%"
        params.extend([like_term, like_term, like_term, like_term])

    # Sortier-Optionen
    if sort_by == "price_asc":
        query += " ORDER BY CASE WHEN r.price_num IS NULL THEN 1 ELSE 0 END, r.price_num ASC, r.id DESC"
    elif sort_by == "price_desc":
        query += " ORDER BY CASE WHEN r.price_num IS NULL THEN 1 ELSE 0 END, r.price_num DESC, r.id DESC"
    elif sort_by == "oldest":
        query += " ORDER BY r.id ASC"
    else:  # newest (Standard)
        query += " ORDER BY r.id DESC"

    query += " LIMIT ? OFFSET ?"
    params.extend([limit, max(0, int(offset or 0))])

    rows = conn.execute(query, params).fetchall()
    conn.close()

    results = []
    for row in rows:
        d = dict(row)
        try:
            d["images"] = json.loads(d.get("images_json") or "[]")
        except:
            d["images"] = []

        # Preisverlauf aufbereiten & Preisreduzierungen erkennen
        try:
            history = json.loads(d.get("price_history") or "[]")
        except:
            history = []
        d["price_history"] = history

        d["price_reduced"] = False
        d["old_price"] = ""
        d["price_diff"] = ""
        if len(history) >= 2:
            prev_entry = history[-2]
            prev_p = prev_entry.get("price")
            curr_p = d.get("price_num")
            if prev_p is not None and curr_p is not None and curr_p < prev_p:
                d["price_reduced"] = True
                d["old_price"] = prev_entry.get("price_text") or f"{prev_p:.0f} €"
                diff = prev_p - curr_p
                percent = int(round((diff / prev_p) * 100)) if prev_p > 0 else 0
                d["price_diff"] = f"-{diff:.0f} € (-{percent}%)"

        # Online-Dauer berechnen
        pub_date = d.get("published_date") or ""
        if pub_date:
            d["online_duration"] = format_relative_time(pub_date)
        else:
            d["online_duration"] = format_relative_time(d.get("found_at"))

        d["found_at_formatted"] = format_datetime_str(d.get("found_at"))

        try:
            d["deal_score"] = json.loads(d.get("deal_score_json") or "{}")
        except Exception:
            d["deal_score"] = {}

        try:
            d["safety_score"] = json.loads(d.get("safety_score_json") or "{}")
        except Exception:
            d["safety_score"] = {}

        try:
            d["negotiation"] = json.loads(d.get("negotiation_json") or "{}")
        except Exception:
            d["negotiation"] = {}

        d["notes"] = d.get("notes") or ""
        d["platform"] = d.get("platform") or "kleinanzeigen"
        d["country"] = (d.get("country") or "DE").upper()
        d["is_online"] = bool(d.get("is_online", 1))
        d["is_reserved"] = bool(d.get("is_reserved", 0))
        d["negotiable"] = bool(d.get("negotiable", 0))
        d["views_count"] = d.get("views_count") or ""
        try:
            d["seller"] = json.loads(d.get("seller_json") or "{}")
        except Exception:
            d["seller"] = {}

        results.append(d)
    return results

def recheck_existing_results_for_search(search_id: int) -> Dict[str, int]:
    """
    Überprüft alle bereits für eine Suche gespeicherten Inserate gegen die aktualisierten Kriterien.
    - Anzeigen, die die Kriterien NICHT mehr erfüllen, werden gelöscht.
    - Anzeigen, die WEITERHIN passen, bleiben vollständig erhalten (inkl. status: 'read', 'starred', Notizen).
    """
    search = get_search(search_id)
    if not search:
        return {"kept": 0, "removed": 0}

    from app.scraper import matches_keywords, detect_ad_country
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM results WHERE search_id = ?", (search_id,))
    rows = cursor.fetchall()

    min_p = search.get("min_price")
    max_p = search.get("max_price")
    shipping_req = search.get("shipping_type", "all")
    search_platform = search.get("platform", "both")

    kept = 0
    removed = 0
    for row in rows:
        r = dict(row)
        res_id = r["id"]

        # 1. Preisgrenzen prüfen
        p_num = r.get("price_num")
        if p_num is not None:
            if min_p is not None and p_num < min_p:
                cursor.execute("DELETE FROM results WHERE id = ?", (res_id,))
                removed += 1
                continue
            if max_p is not None and p_num > max_p:
                cursor.execute("DELETE FROM results WHERE id = ?", (res_id,))
                removed += 1
                continue

        # 2. Versandoption prüfen
        if shipping_req == "shipping_only" and not r.get("shipping_possible"):
            cursor.execute("DELETE FROM results WHERE id = ?", (res_id,))
            removed += 1
            continue
        elif shipping_req == "pickup_only" and r.get("shipping_possible"):
            cursor.execute("DELETE FROM results WHERE id = ?", (res_id,))
            removed += 1
            continue

        # 3. Plattform & Land prüfen
        item_platform = r.get("platform", "kleinanzeigen")
        if search_platform != "both" and search_platform != item_platform:
            cursor.execute("DELETE FROM results WHERE id = ?", (res_id,))
            removed += 1
            continue

        allowed_countries = search.get("countries") or ["DE"]
        stored_country = (r.get("country") or "DE").upper()
        detected_country = detect_ad_country(
            location=r.get("location", ""),
            default_country=stored_country,
            price_text=r.get("price", "")
        )
        if detected_country not in allowed_countries:
            cursor.execute("DELETE FROM results WHERE id = ?", (res_id,))
            removed += 1
            continue
        if detected_country != stored_country:
            cursor.execute("UPDATE results SET country = ? WHERE id = ?", (detected_country, res_id))

        # 4. Suchbegriffe & Ausschlusskriterien prüfen
        matched, reason = matches_keywords(
            search_criteria=search,
            title=r.get("title", ""),
            description=r.get("description", ""),
            ocr_text=r.get("ocr_text", "")
        )
        if not matched:
            cursor.execute("DELETE FROM results WHERE id = ?", (res_id,))
            removed += 1
            continue

        # Passt weiterhin! Status (read, starred), Notizen usw. bleiben unangetastet
        cursor.execute("UPDATE results SET match_reason = ? WHERE id = ?", (reason, res_id))
        kept += 1

    conn.commit()
    conn.close()
    return {"kept": kept, "removed": removed}

def clear_results(search_id: Optional[int] = None):
    """Löscht vorhandene Treffer (für einen bestimmten Suchauftrag oder komplett)."""
    conn = get_db()
    if search_id is not None:
        conn.execute("DELETE FROM results WHERE search_id = ?", (search_id,))
    else:
        conn.execute("DELETE FROM results")
    conn.commit()
    conn.close()

def update_result_status(result_id: int, status: str):
    conn = get_db()
    conn.execute("UPDATE results SET status = ? WHERE id = ?", (status, result_id))
    conn.commit()
    conn.close()

def mark_all_results_as_read(search_id: Optional[int] = None):
    conn = get_db()
    if search_id:
        conn.execute("UPDATE results SET status = 'read' WHERE search_id = ? AND status = 'new'", (search_id,))
    else:
        conn.execute("UPDATE results SET status = 'read' WHERE status = 'new'")
    conn.commit()
    conn.close()

def get_stats() -> Dict[str, int]:
    conn = get_db()
    total_searches = conn.execute("SELECT COUNT(*) FROM searches").fetchone()[0]
    active_searches = conn.execute("SELECT COUNT(*) FROM searches WHERE is_active = 1").fetchone()[0]
    total_results = conn.execute("""
        SELECT COUNT(*) FROM results r
        LEFT JOIN searches s ON r.search_id = s.id
        WHERE r.status != 'dismissed'
          AND (s.is_active = 1 OR s.id IS NULL)
          AND (r.is_online = 1 OR r.status = 'starred' OR (r.notes IS NOT NULL AND TRIM(r.notes) != ''))
    """).fetchone()[0]
    new_results = conn.execute("""
        SELECT COUNT(*) FROM results r
        LEFT JOIN searches s ON r.search_id = s.id
        WHERE r.status = 'new'
          AND r.is_online = 1
          AND (s.is_active = 1 OR s.id IS NULL)
    """).fetchone()[0]
    starred_results = conn.execute("SELECT COUNT(*) FROM results WHERE status = 'starred'").fetchone()[0]
    offline_results = conn.execute("SELECT COUNT(*) FROM results WHERE is_online = 0").fetchone()[0]
    conn.close()
    return {
        "total_searches": total_searches,
        "active_searches": active_searches,
        "total_results": total_results,
        "new_results": new_results,
        "starred_results": starred_results,
        "offline_results": offline_results
    }
