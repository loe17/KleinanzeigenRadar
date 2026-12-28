import re
import time
import random
import logging
import json
import urllib.parse
from typing import List, Dict, Any, Optional, Tuple, Callable
import requests
from bs4 import BeautifulSoup

from app.config import DEFAULT_USER_AGENT
from app.ocr import analyze_listing_images
from app.facebook_scraper import scrape_facebook_marketplace
from app.database import get_setting

logger = logging.getLogger(__name__)

BASE_URL = "https://www.kleinanzeigen.de"

SUPPORTED_COUNTRIES: Dict[str, Dict[str, Any]] = {
    "DE": {"name": "Deutschland", "fb_slug": "berlin", "markers": ["deutschland", "germany"]},
    "AT": {"name": "Österreich", "fb_slug": "vienna", "markers": ["österreich", "oesterreich", "austria", "wien", "graz", "linz", "salzburg", "innsbruck", "klagenfurt"]},
    "CH": {"name": "Schweiz", "fb_slug": "zurich", "markers": ["schweiz", "switzerland", "zürich", "zurich", "basel", "bern", "genf", "luzern", "st. gallen"]},
    "NL": {"name": "Niederlande", "fb_slug": "amsterdam", "markers": ["niederlande", "netherlands", "holland", "amsterdam", "rotterdam", "utrecht", "eindhoven"]},
    "BE": {"name": "Belgien", "fb_slug": "brussels", "markers": ["belgien", "belgium", "brüssel", "brussels", "antwerpen", "gent"]},
    "LU": {"name": "Luxemburg", "fb_slug": "luxembourg", "markers": ["luxemburg", "luxembourg"]},
    "FR": {"name": "Frankreich", "fb_slug": "paris", "markers": ["frankreich", "france", "paris", "straßburg", "strasbourg", "lyon", "metz"]},
    "PL": {"name": "Polen", "fb_slug": "warsaw", "markers": ["polen", "poland", "warschau", "warsaw", "breslau", "wroclaw", "stettin", "szczecin", "posen"]},
    "CZ": {"name": "Tschechien", "fb_slug": "prague", "markers": ["tschechien", "czech", "prag", "prague", "pilsen", "brünn"]},
    "DK": {"name": "Dänemark", "fb_slug": "copenhagen", "markers": ["dänemark", "daenemark", "denmark", "kopenhagen", "copenhagen", "aarhus"]},
    "IT": {"name": "Italien", "fb_slug": "milan", "markers": ["italien", "italy", "mailand", "milan", "bozen", "rom", "turin"]},
}


_US_STATE_ABBREVS = {
    "al", "ak", "az", "ar", "ca", "co", "ct", "dc", "fl", "ga", "hi", "id", "il",
    "in", "ia", "ks", "ky", "la", "me", "md", "ma", "mi", "mn", "ms", "mo", "mt",
    "ne", "nv", "nh", "nj", "nm", "ny", "nc", "nd", "oh", "ok", "or", "pa", "ri",
    "sc", "sd", "tn", "tx", "ut", "vt", "va", "wa", "wv", "wi", "wy"
}


def detect_ad_country(
    location: str,
    default_country: str = "DE",
    price_text: str = "",
    currency: str = "",
    country_hint: str = ""
) -> str:
    """
    Erkennt das Land einer Anzeige anhand von explizitem Country-Hint, Währung ($, £, CHF, ...),
    US-Bundesstaaten, PLZ-Präfixen und Standort-Markern (Standard: DE).
    """
    # 1. Expliziter 2-Buchstaben-ISO-Code (z. B. aus Facebook reverse_geocode)
    hint = (country_hint or "").strip().upper()
    if len(hint) == 2 and hint.isalpha():
        return hint

    # 2. Währungsprüfung (Dollar/Pfund/etc. schließen Deutschland/Eurozone zuverlässig aus)
    cur = (currency or "").strip().upper()
    p_low = (price_text or "").lower()
    if cur in ("USD", "US$") or "us$" in p_low or "usd" in p_low:
        return "US"
    if cur in ("CAD", "CA$") or "ca$" in p_low or "cad" in p_low:
        return "CA"
    if cur in ("AUD", "AU$") or "au$" in p_low or "aud" in p_low:
        return "AU"
    if cur == "GBP" or "£" in p_low or "gbp" in p_low:
        return "GB"
    if "$" in p_low:
        return "US"
    if cur == "CHF" or "chf" in p_low or re.search(r"\bfr\.\s*\d", p_low):
        return "CH"
    if cur == "PLN" or "pln" in p_low or "zł" in p_low:
        return "PL"
    if cur == "CZK" or "czk" in p_low or "kč" in p_low:
        return "CZ"
    if cur == "DKK" or "dkk" in p_low:
        return "DK"

    if not location:
        return default_country
    loc_low = location.lower().strip()

    # 3. US-Bundesstaat-Suffix (z. B. "Compton, CA", "Reno, NV", "Montclair, NJ")
    m_us_state = re.search(r",\s*([a-z]{2})(?:\s+\d{5})?$", loc_low)
    if m_us_state and m_us_state.group(1) in _US_STATE_ABBREVS:
        return "US"

    # 4. Länder-Präfixe bei Postleitzahlen (z. B. A-1010, CH-8000, NL-1012, PL-00-001)
    prefix_map = {
        "a-": "AT", "at-": "AT",
        "ch-": "CH",
        "nl-": "NL",
        "be-": "BE",
        "lu-": "LU", "l-": "LU",
        "fr-": "FR", "f-": "FR",
        "pl-": "PL",
        "cz-": "CZ",
        "dk-": "DK",
        "it-": "IT", "i-": "IT",
        "de-": "DE", "d-": "DE",
    }
    for pfx, code in prefix_map.items():
        if re.search(rf"(?:^|\s){re.escape(pfx)}\d", loc_low):
            return code

    for code, cfg in SUPPORTED_COUNTRIES.items():
        if code == "DE":
            continue
        for marker in cfg["markers"]:
            if re.search(rf"\b{re.escape(marker)}\b", loc_low):
                return code

    return default_country

DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": BASE_URL,
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1"
}

def clean_slug(text: str) -> str:
    """Wandelt einen Suchbegriff in einen suchmaschinenfreundlichen Kleinanzeigen-Slug um."""
    if not text:
        return ""
    t = text.lower().strip()
    t = t.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    t = re.sub(r"[^a-z0-9]+", "-", t)
    return t.strip("-")

def build_search_url_for_query(
    query: str = "",
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
    postal_code: str = "",
    radius: int = 0,
    page: int = 1,
    exclude_wanted: bool = False
) -> str:
    """Baut eine moderne SEO-URL für Kleinanzeigen basierend auf Parametern."""
    parts = []

    # Gesuche serverseitig ausschließen (nur echte Angebote abrufen)
    if exclude_wanted:
        parts.append("anzeige:angebote")

    # Preis-Pfad
    has_min = min_price is not None and str(min_price).strip() != ""
    has_max = max_price is not None and str(max_price).strip() != ""
    if has_min or has_max:
        min_s = str(int(float(min_price))) if has_min else ""
        max_s = str(int(float(max_price))) if has_max else ""
        parts.append(f"preis:{min_s}:{max_s}")

    # Seitenzahl (für Pagination)
    if page and int(page) > 1:
        parts.append(f"seite:{int(page)}")

    # PLZ & Umkreis
    plz_clean = str(postal_code).strip() if postal_code else ""
    if plz_clean:
        if radius and int(radius) > 0:
            parts.append(f"{plz_clean}/umkreis:{int(radius)}")
        else:
            parts.append(f"{plz_clean}")

    # Suchbegriff
    slug = clean_slug(query)
    if slug:
        parts.append(slug)

    path = "/".join(parts)
    if path:
        return f"{BASE_URL}/s-{path}/k0?sortingField=SORTING_DATE"
    return f"{BASE_URL}/s-k0?sortingField=SORTING_DATE"

def build_search_url(search: Dict[str, Any]) -> str:
    """Kompatibilitäts-Funktion: Baut die Such-URL für einen Suchauftrag."""
    query = search.get("query", "")
    terms = search.get("terms") or []
    if terms:
        includes = [t["text"] for t in terms if t.get("type") == "include" and t.get("text")]
        if includes:
            query = includes[0]

    return build_search_url_for_query(
        query=query,
        min_price=search.get("min_price"),
        max_price=search.get("max_price"),
        postal_code=search.get("postal_code", ""),
        radius=search.get("radius", 0),
        exclude_wanted=bool(search.get("exclude_wanted", False))
    )

def fetch_live_result_count(
    query: str = "",
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
    postal_code: str = "",
    radius: int = 0
) -> int:
    """Fragt bei Kleinanzeigen die aktuelle Anzahl an Treffern für eine Suche ab."""
    if "|" in query:
        alts = [a.strip() for a in query.split("|") if a.strip()]
        total = 0
        for alt in alts:
            total += fetch_live_result_count(
                query=alt,
                min_price=min_price,
                max_price=max_price,
                postal_code=postal_code,
                radius=radius
            )
        return total

    url = build_search_url_for_query(
        query=query,
        min_price=min_price,
        max_price=max_price,
        postal_code=postal_code,
        radius=radius
    )
    try:
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=8)
        if resp.status_code != 200:
            logger.warning(f"Live-Count Abfrage gab Status {resp.status_code} zurück für {url}")
            return 0

        soup = BeautifulSoup(resp.text, "html.parser")
        summary = (
            soup.find(id="srp-breadcrumb-summary")
            or soup.find(class_="breadcrump-summary")
            or soup.find(class_="breadcrumb-summary")
        )
        if not summary:
            return 0
        summary_text = summary.get_text(" ", strip=True)
        match = re.search(r"([\d.,]+)\s*Ergebnisse", summary_text)
        if match:
            clean_num = match.group(1).replace(".", "").replace(",", "")
            return int(clean_num)
        return 0
    except Exception as e:
        logger.warning(f"Fehler bei Live-Count Abfrage für '{query}': {e}")
        return 0


def _build_query_combinations(include_terms: List[str], max_combos: Optional[int] = None) -> List[str]:
    """Erzeugt bereinigte Suchanfragen aus Include-Begriffen (kombiniert alle per UND, splittet bei |, unlimitiert)."""
    if not include_terms:
        return [""]
    term_options = []
    for it in include_terms:
        if "|" in it:
            alts = [re.sub(r"[*?\"']+", "", a).strip() for a in it.split("|")]
            alts = [a for a in alts if a]
            term_options.append(alts if alts else [""])
        else:
            cleaned = re.sub(r"[*?\"']+", "", it).strip()
            term_options.append([cleaned] if cleaned else [""])

    import itertools
    search_queries = []
    seen_queries = set()
    for combo in itertools.product(*term_options):
        q = " ".join(part for part in combo if part).strip()
        if q and q not in seen_queries:
            seen_queries.add(q)
            search_queries.append(q)
        if max_combos is not None and len(search_queries) >= max_combos:
            break
    return search_queries or [""]


def fetch_live_preview_stats(
    terms: List[Dict[str, str]],
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
    postal_code: str = "",
    radius: int = 0,
    search_in_description: bool = True,
    case_sensitive: bool = False,
    exclude_wanted: bool = False
) -> Dict[str, Any]:
    """
    Prüft die erste Ergebnisseite auf Kleinanzeigen und wendet striktes UND + Ausschlussbegriffe
    sowie Preisgrenzen lokal an, damit die Live-Vorschau exakt zur echten Suchlogik passt.
    """
    include_terms = [t["text"].strip() for t in (terms or []) if t.get("type", "include") == "include" and t.get("text", "").strip()]
    if not include_terms:
        return {"count": 0, "page_total": 0, "page_matched": 0, "estimated_strict": 0, "query_count": 0}

    queries = _build_query_combinations(include_terms, max_combos=None)
    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)

    unique_ads: Dict[str, Dict[str, Any]] = {}
    platform_counts: List[int] = []

    for q in queries:
        url = build_search_url_for_query(
            query=q,
            min_price=min_price,
            max_price=max_price,
            postal_code=postal_code or "",
            radius=radius or 0,
            page=1,
            exclude_wanted=exclude_wanted
        )
        try:
            resp = session.get(url, headers=DEFAULT_HEADERS, timeout=8)
            if resp.status_code != 200:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
            summary = (
                soup.find(id="srp-breadcrumb-summary")
                or soup.find(class_="breadcrump-summary")
                or soup.find(class_="breadcrumb-summary")
            )
            if summary:
                m = re.search(r"([\d.,]+)\s*Ergebnisse", summary.get_text(" ", strip=True))
                if m:
                    platform_counts.append(int(m.group(1).replace(".", "").replace(",", "")))
            for ad in parse_articles_from_soup(soup):
                unique_ads[ad["adid"]] = ad
        except Exception as e:
            logger.debug(f"Live-Preview Abruf fehlgeschlagen für '{q}': {e}")

    search_criteria = {
        "terms": terms,
        "case_sensitive": case_sensitive,
        "search_in_description": search_in_description,
        "exclude_wanted": exclude_wanted
    }

    page_matched = 0
    for ad in unique_ads.values():
        num_p = ad.get("numeric_price")
        if num_p is not None:
            if min_price is not None and num_p < float(min_price):
                continue
            if max_price is not None and num_p > float(max_price):
                continue
        ok, _ = matches_keywords(
            search_criteria=search_criteria,
            title=ad.get("title", ""),
            description=ad.get("description", ""),
            ocr_text=""
        )
        if ok:
            page_matched += 1

    page_total = len(unique_ads)
    # Deduplizierte Plattform-Schätzung (max statt blinder Addition bei UND/ODER-Überlappung)
    platform_total = max(platform_counts) if platform_counts else page_total
    if len(queries) > 1 and platform_counts:
        # Bei echten ODER-Alternativen leicht skalieren, gedeckelt auf Summe
        platform_total = min(sum(platform_counts), max(platform_counts) + int(sum(platform_counts[1:]) * 0.7))

    if page_total > 0:
        ratio = page_matched / page_total
        estimated_strict = max(page_matched, int(round(platform_total * ratio))) if page_matched > 0 else 0
    else:
        estimated_strict = 0

    return {
        "count": estimated_strict,
        "platform_count": platform_total,
        "page_total": page_total,
        "page_matched": page_matched,
        "estimated_strict": estimated_strict,
        "query_count": len(queries)
    }

def parse_price(price_str: str) -> Optional[float]:
    """Wandelt einen Preis-String wie '120 € VB' oder '1.250 €' in eine Zahl um."""
    if not price_str:
        return None
    cleaned = price_str.lower().strip()
    if "zu verschenken" in cleaned:
        return 0.0
    # Zahlen mit Punkten/Kommas herausfiltern
    match = re.search(r"(\d+(?:[.]\d+)*(?:,\d+)?)", cleaned)
    if match:
        num_str = match.group(1).replace(".", "").replace(",", ".")
        try:
            return float(num_str)
        except ValueError:
            return None
    return None

def _analyze_ad_page_status(resp: requests.Response, platform: str = "kleinanzeigen") -> Dict[str, Any]:
    """Analysiert eine HTTP-Antwort einer Detailseite auf Online-/Offline-/Reserviert-Status."""
    if resp.status_code in (404, 410):
        return {"is_online": False, "is_reserved": False, "reason": f"HTTP {resp.status_code}"}
    if resp.status_code != 200:
        # Bei 429, 5xx o. ä. keine vorschnelle Offline-Markierung
        return {"is_online": None, "is_reserved": False, "reason": f"HTTP {resp.status_code}"}

    html_low = (resp.text or "").lower()
    final_url = (resp.url or "").lower()

    if platform == "facebook":
        fb_offline_markers = (
            "dieser inhalt ist derzeit nicht verfügbar",
            "this content isn't available",
            "this listing is no longer available",
            "dieses angebot ist nicht mehr verfügbar",
        )
        if any(m in html_low for m in fb_offline_markers):
            return {"is_online": False, "is_reserved": False, "reason": "Facebook-Inserat nicht mehr verfügbar"}
        return {"is_online": True, "is_reserved": False, "reason": "online"}

    # Kleinanzeigen: Redirect weg von /s-anzeige/ deutet auf gelöschte/abgelaufene Anzeige hin
    if final_url and "/s-anzeige/" not in final_url:
        return {"is_online": False, "is_reserved": False, "reason": "Redirect auf Übersicht (Anzeige entfernt)"}

    offline_phrases = (
        "die gewünschte anzeige ist nicht mehr verfügbar",
        "diese anzeige ist leider nicht mehr verfügbar",
        "diese anzeige wurde gelöscht",
        "anzeige wurde gelöscht",
        "anzeige ist nicht mehr online",
        "gelöscht oder deaktiviert",
        "die anzeige wurde deaktiviert",
        "viewad-ad-deleted",
        "viewad-deleted-banner",
    )
    if any(p in html_low for p in offline_phrases):
        return {"is_online": False, "is_reserved": False, "reason": "Anzeige laut Kleinanzeigen gelöscht/deaktiviert"}

    soup = BeautifulSoup(resp.text, "html.parser")
    if soup.find(id="srchrslt-adexpired"):
        return {"is_online": False, "is_reserved": False, "reason": "Anzeige abgelaufen (#srchrslt-adexpired)"}

    title_el = soup.find(id="viewad-title")
    desc_el = soup.find(id="viewad-description-text")

    if soup.select_one(".badge-sold"):
        return {"is_online": False, "is_reserved": False, "reason": "Anzeige als verkauft markiert"}

    if title_el:
        title_classes = " ".join(title_el.get("class") or []).lower()
        title_txt = title_el.get_text(" ", strip=True)
        title_low = title_txt.lower()
        if "is-sold" in title_classes or title_low.startswith("verkauft") or "verkauft •" in title_low:
            return {"is_online": False, "is_reserved": False, "reason": "Anzeige verkauft"}
        if title_low.startswith("gelöscht") or "gelöscht •" in title_low:
            return {"is_online": False, "is_reserved": False, "reason": "Anzeige gelöscht"}

    if not title_el and not desc_el:
        # Wenn weder Titel noch Beschreibung im DOM sind und ein Fehlerhinweis existiert
        if "nicht mehr verfügbar" in html_low or "nicht gefunden" in html_low or "gelöscht" in html_low:
            return {"is_online": False, "is_reserved": False, "reason": "Anzeigendetails nicht mehr vorhanden"}

    is_reserved = False
    if soup.find(id="viewad-reserved") or soup.select_one(".boxedarticle--reserved, .ad-reserved"):
        is_reserved = True
    elif title_el:
        title_txt = title_el.get_text(" ", strip=True).lower()
        if title_txt.startswith("reserviert") or "reserviert •" in title_txt:
            is_reserved = True

    return {"is_online": True, "is_reserved": is_reserved, "reason": "reserved" if is_reserved else "online"}


def check_ad_online_status(
    ad_url: str,
    platform: str = "kleinanzeigen",
    session: Optional[requests.Session] = None
) -> Dict[str, Any]:
    """Prüft, ob ein gespeichertes Inserat noch online, reserviert oder gelöscht ist."""
    if not ad_url or not ad_url.startswith("http"):
        return {"is_online": None, "is_reserved": False, "reason": "Ungültige URL"}

    client = session or requests
    headers = dict(DEFAULT_HEADERS)
    if platform == "facebook":
        fb_cookie = get_setting("facebook_session_cookie", "")
        if fb_cookie and fb_cookie.strip():
            headers["Cookie"] = fb_cookie.strip()

    try:
        resp = client.get(ad_url, headers=headers, timeout=10, allow_redirects=True)
        return _analyze_ad_page_status(resp, platform=platform)
    except Exception as e:
        logger.debug(f"Verfügbarkeitsprüfung fehlgeschlagen für {ad_url}: {e}")
        return {"is_online": None, "is_reserved": False, "reason": str(e)}


def _extract_seller_info(soup: BeautifulSoup) -> Dict[str, Any]:
    """Extrahiert Verkäufer-Metadaten (Name, Privat/Gewerblich, Aktiv seit, Badges, User-ID)."""
    seller: Dict[str, Any] = {}
    contact = soup.find(id="viewad-contact") or soup.select_one(".userprofile-vip") or soup

    name_el = (
        contact.select_one(".userprofile-vip a")
        or contact.select_one(".userprofile-vip .text-body-regular-strong")
        or soup.select_one("#viewad-bizteaser--title a")
        or soup.select_one(".userprofile-vip")
    )
    if name_el:
        name_txt = name_el.get_text(" ", strip=True)
        if name_txt:
            seller["name"] = name_txt[:80]

    # User-ID aus Bestandsliste-Link
    user_link = soup.find("a", href=re.compile(r"userId=\d+"))
    if user_link:
        m_uid = re.search(r"userId=(\d+)", user_link.get("href", ""))
        if m_uid:
            seller["user_id"] = m_uid.group(1)

    profile_box = soup.find(id="viewad-profile-box") or soup.select_one("#viewad-contact") or soup
    profile_text = profile_box.get_text(" ", strip=True) if profile_box else ""

    if "gewerblich" in profile_text.lower() or soup.find(id="viewad-bizteaser--title"):
        seller["type"] = "commercial"
    elif profile_text:
        seller["type"] = "private"

    m_since = re.search(r"Aktiv seit\s+(\d{1,2}\.\d{1,2}\.\d{4})", profile_text)
    if m_since:
        seller["since"] = m_since.group(1)

    badges = []
    for b_el in soup.select(".userbadges-profile-badge, .userbadge-tag, [class*='userbadge']"):
        b_txt = b_el.get_text(" ", strip=True)
        if b_txt and len(b_txt) < 60 and b_txt not in badges:
            badges.append(b_txt)
    if badges:
        seller["badges"] = badges[:6]

    return seller


def _extract_ad_rich_fields(soup: BeautifulSoup, ad_url: str = "") -> Dict[str, Any]:
    """Extrahiert strukturierte Zusatzdaten aus einer Kleinanzeigen-Detailseite (inspiriert von ebay-kleinanzeigen-api)."""
    # Titel
    title = ""
    title_el = soup.find(id="viewad-title")
    if title_el:
        raw_t = title_el.get_text(" ", strip=True)
        title = raw_t.split(" • ")[-1].strip() if " • " in raw_t else raw_t

    # Preis & VB
    price_text = ""
    price_el = soup.find(id="viewad-price")
    if price_el:
        price_text = price_el.get_text(" ", strip=True)
    price_num = parse_price(price_text)
    negotiable = "vb" in price_text.lower()

    # Standort & PLZ
    location = ""
    postal_code = ""
    loc_el = soup.find(id="viewad-locality")
    if loc_el:
        location = loc_el.get_text(" ", strip=True)
        m_plz = re.search(r"\b(\d{5})\b", location)
        if m_plz:
            postal_code = m_plz.group(1)

    # Versand
    shipping_el = soup.select_one(".boxedarticle--details--shipping")
    shipping_text = shipping_el.get_text(" ", strip=True).lower() if shipping_el else ""
    shipping_possible = ("versand" in shipping_text) and ("nur abholung" not in shipping_text)

    # Kategorien (Breadcrumbs)
    categories = []
    for c_el in soup.select(".breadcrump-link"):
        c_txt = c_el.get_text(" ", strip=True)
        if c_txt and c_txt.lower() not in ("kleinanzeigen", "alle kategorien") and c_txt not in categories:
            categories.append(c_txt)

    # Strukturierte Details (#viewad-details)
    details: Dict[str, str] = {}
    details_box = soup.find(id="viewad-details")
    if details_box:
        for li in details_box.select("li.addetailslist--detail"):
            val_el = li.select_one(".addetailslist--detail--value")
            if val_el:
                val = val_el.get_text(" ", strip=True)
                full_li = li.get_text(" ", strip=True)
                key = full_li.replace(val, "").strip().rstrip(":")
                if key and val:
                    details[key] = val

    # Ausstattung / Features (#viewad-configuration)
    features = []
    conf_box = soup.find(id="viewad-configuration")
    if conf_box:
        for tag in conf_box.select(".checktag"):
            ft = tag.get_text(" ", strip=True)
            if ft and ft not in features:
                features.append(ft)

    # Verkäufer-Infos
    seller = _extract_seller_info(soup)

    # Aufrufe (falls im HTML vorhanden)
    views_count = ""
    views_el = soup.find(id="viewad-cntr-num")
    if views_el:
        views_count = views_el.get_text(strip=True)

    # Ad-ID aus URL oder DOM
    ad_id = ""
    m_id = re.search(r"/(\d+)(?:-\d+-\d+)?/?$", ad_url or "")
    if m_id:
        ad_id = m_id.group(1)

    return {
        "ad_id": ad_id,
        "title": title,
        "price_text": price_text,
        "price_num": price_num,
        "negotiable": negotiable,
        "location": location,
        "postal_code": postal_code,
        "shipping_possible": shipping_possible,
        "categories": categories,
        "details": details,
        "features": features,
        "seller": seller,
        "views_count": views_count,
    }


def fetch_ad_details_extended(
    ad_url: str,
    headers: Dict[str, str],
    session: Optional[requests.Session] = None
) -> Dict[str, Any]:
    """Ruft die Detailseite einer Anzeige ab inkl. Online-/Reserviert-Status und strukturierter Zusatzdaten."""
    empty_res = {
        "description": "",
        "images": [],
        "published_date": "",
        "is_online": None,
        "is_reserved": False,
        "reason": "",
        "title": "",
        "price_text": "",
        "price_num": None,
        "negotiable": False,
        "location": "",
        "postal_code": "",
        "shipping_possible": False,
        "categories": [],
        "details": {},
        "features": [],
        "seller": {},
        "views_count": "",
    }
    try:
        time.sleep(random.uniform(0.1, 0.25))  # Kurze Pause
        client = session or requests
        resp = client.get(ad_url, headers=headers, timeout=10, allow_redirects=True)
        status_info = _analyze_ad_page_status(resp, platform="kleinanzeigen")
        if status_info["is_online"] is False or resp.status_code != 200:
            return {
                **empty_res,
                "is_online": status_info["is_online"],
                "is_reserved": status_info["is_reserved"],
                "reason": status_info["reason"],
            }

        soup = BeautifulSoup(resp.text, "html.parser")

        # Vollständige Beschreibung extrahieren
        desc_elem = soup.find(id="viewad-description-text")
        full_description = desc_elem.get_text(separator="\n", strip=True) if desc_elem else ""

        # Große Galerie-Bilder extrahieren
        image_urls = []
        gallery = soup.find_all("img", id=re.compile(r"viewad-image"))
        for img in gallery:
            src = img.get("src") or img.get("data-src")
            if src and src.startswith("http") and src not in image_urls:
                image_urls.append(src)

        # Falls keine Hauptbilder gefunden, Thumbnails aus Galerie prüfen
        if not image_urls:
            thumbnails = soup.select(".galleryimage-element img")
            for img in thumbnails:
                src = img.get("data-src") or img.get("src")
                if src and src.startswith("http") and src not in image_urls:
                    image_urls.append(src)

        # Veröffentlichungsdatum aus Detailansicht
        published_date = ""
        extra_info = soup.find(id="viewad-extra-info")
        if extra_info:
            date_span = extra_info.find("span")
            if date_span:
                published_date = date_span.get_text(strip=True)

        rich = _extract_ad_rich_fields(soup, ad_url=resp.url or ad_url)

        # Optionaler leichtgewichtiger Views-Abruf (falls nicht direkt im HTML)
        if not rich["views_count"] and rich["ad_id"]:
            try:
                v_resp = client.get(
                    f"{BASE_URL}/s-vac-inc-get.json?adId={rich['ad_id']}",
                    headers={**headers, "Accept": "application/json"},
                    timeout=3
                )
                if v_resp.status_code == 200:
                    v_data = v_resp.json()
                    if isinstance(v_data, dict) and v_data.get("numVisits") is not None:
                        rich["views_count"] = str(v_data["numVisits"])
            except Exception:
                pass

        return {
            **empty_res,
            **rich,
            "description": full_description,
            "images": image_urls,
            "published_date": published_date,
            "is_online": status_info["is_online"],
            "is_reserved": status_info["is_reserved"],
            "reason": status_info["reason"],
        }
    except Exception as e:
        logger.warning(f"Fehler beim Laden der Detailseite {ad_url}: {e}")
        return {**empty_res, "reason": str(e)}


def fetch_ad_details(
    ad_url: str,
    headers: Dict[str, str],
    session: Optional[requests.Session] = None
) -> Tuple[str, List[str], str]:
    """Ruft die Detailseite einer Anzeige ab für vollständige Beschreibung, Galerie-Bilder und Datum."""
    details = fetch_ad_details_extended(ad_url, headers, session=session)
    return details["description"], details["images"], details["published_date"]

def compile_keyword_pattern(term: str, case_sensitive: bool = False) -> re.Pattern:
    """Wandelt einen Such- oder Ausschlussbegriff mit optionalen Wildcards (*, ?) in ein Regex um.
    
    Unterstützt flexible Wortbestandteil-, Einheiten- und Wortgrenzen-Suche:
      *15*        -> Sucht '15' irgendwo im Wort/Text (z. B. '15Zoll', 'XPS15', '15 Zoll')
      15*         -> Sucht '15' am Wortanfang (z. B. '15Zoll', '15cm')
      15*" / 15"  -> Erkennt 15 Zoll / 15 inch flexibel ('15,6 Zoll', '15 Zoll', '15,6"', '15"', '15-Zoll', '15 inch')
      Laptop      -> Findet sowohl 'Laptop' als auch das deutsche Synonym 'Notebook'
      *16*GB      -> Findet '16GB', '16 GB', '16-GB', 'RAM: 16 GB', '16 GB RAM'
      16GB / 16 GB-> Automatische Toleranz für optionale Leerzeichen zwischen Zahl & Einheit
      *defekt*    -> Findet 'Teildefekt', 'defekt', 'Defektgerät'
      defekt      -> Findet nur 'defekt', aber nicht 'Teildefekt'
      Dell Lat*   -> Findet 'Dell Latitude'
    """
    term = term.strip()
    if not term:
        return re.compile(r"$^")

    # 0. ODER-Syntax unterstützen (z. B. "Laptop | Notebook" oder "Sofa | Couch")
    if "|" in term:
        alts = [a.strip() for a in term.split("|") if a.strip()]
        if len(alts) > 1:
            sub_patterns = [compile_keyword_pattern(alt, case_sensitive).pattern for alt in alts]
            combined_pattern = f"(?:(?:{')|(?:'.join(sub_patterns)}))"
            flags = 0 if case_sensitive else re.IGNORECASE
            return re.compile(combined_pattern, flags)
        elif len(alts) == 1:
            term = alts[0]
        else:
            return re.compile(r"$^")

    t_clean = term.lower().strip()
    # 1. Synonym-Erkennung für Laptop / Notebook im deutschen Sprachgebrauch
    if t_clean in ("laptop", "laptops"):
        return re.compile(r"\b(?:laptop|notebook)s?\b", 0 if case_sensitive else re.IGNORECASE)
    if t_clean in ("notebook", "notebooks"):
        return re.compile(r"\b(?:notebook|laptop)s?\b", 0 if case_sensitive else re.IGNORECASE)

    # 2. Displaygrößen-Erkennung mit Zoll/Inch/Anführungszeichen (z. B. 15*", 15", 15 Zoll, 14", 17")
    m_inch = re.match(r"^\*?(\d+)(?:[,.]\d+)?\s*(?:\*|\.\*|\.{0,15}\?)?\s*(?:\"|\'\'|“|”|zoll|inch)\*?$", term, re.IGNORECASE)
    if m_inch:
        num = m_inch.group(1)
        p_pre = "" if term.startswith("*") else r"\b"
        # Matcht z. B. 15,6 Zoll, 15 Zoll, 15", 15,6", 15.6", 15-Zoll, 15 inch
        pattern_str = rf"{p_pre}{num}(?:[,.]\d+)?\s*(?:\"|\'\'|“|”|zoll|inch|\b)"
        return re.compile(pattern_str, 0 if case_sensitive else re.IGNORECASE)

    starts_wild = term.startswith("*")
    ends_wild = term.endswith("*")

    core = term.strip("*")
    if not core:
        return re.compile(r".*")

    prefix = "" if starts_wild else (r"\b" if core[0].isalnum() else "")
    suffix = "" if ends_wild else (r"\b" if core[-1].isalnum() else "")

    parts = term.split("*")
    escaped_parts = []
    for p in parts:
        if not p:
            continue
        p_esc = re.escape(p).replace(r"\?", r".")
        # Anführungszeichen als Zoll/Inch tolerieren
        p_esc = re.sub(r'\\"', r'(?:\\"|\'\'|“|”|zoll|inch|\\b)', p_esc)
        # Automatische Toleranz für optionale Leerzeichen zwischen Zahlen und Einheiten (z. B. 16GB -> 16\s*GB)
        p_esc = re.sub(r"(\d+)\\?([a-zA-Z]+)", r"\1\\s*\2", p_esc)
        p_esc = re.sub(r"(\d+)\\\s+([a-zA-Z]+)", r"\1\\s*\2", p_esc)
        p_esc = re.sub(r"\\\s+", r"\\s+", p_esc)
        escaped_parts.append(p_esc)

    inner = r".{0,15}?".join(escaped_parts)
    pattern_str = f"{prefix}{inner}{suffix}"
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(pattern_str, flags)

def matches_keywords(
    search_criteria: Dict[str, Any],
    title: str,
    description: str,
    ocr_text: str,
    matched_term: Optional[str] = None
) -> Tuple[bool, str]:
    """Prüft, ob Suchbegriffe und Ausschlusskriterien erfüllt sind."""
    case_sensitive = bool(search_criteria.get("case_sensitive", False))
    search_in_desc = bool(search_criteria.get("search_in_description", True))

    title_str = title or ""
    desc_str = (description or "") if search_in_desc else ""
    ocr_str = ocr_text or ""

    terms = search_criteria.get("terms") or []
    include_words = []
    exclude_words = []

    if terms:
        for t in terms:
            txt = t.get("text", "").strip()
            if not txt:
                continue
            if t.get("type") == "exclude":
                exclude_words.append(txt)
            else:
                include_words.append(txt)
    else:
        raw_keywords = search_criteria.get("keywords", "") or ""
        lines = [kw.strip() for kw in re.split(r"[,\n]+", raw_keywords) if kw.strip()]
        for kw in lines:
            if kw.startswith("-") or kw.startswith("!"):
                exclude_words.append(kw[1:].strip())
            else:
                include_words.append(kw)

    # Gesuche / "Suche"-Anzeigen ausschließen (falls Option aktiv)
    if search_criteria.get("exclude_wanted"):
        wanted_rx = re.compile(r"\b(?:suche|suchen|gesuch|gesucht)\b", re.IGNORECASE)
        if wanted_rx.search(title_str) or (search_in_desc and wanted_rx.search(desc_str)):
            return False, "Ausgeschlossen: Gesuch / 'Suche'-Anzeige"

    # Ausschlussprüfung: Wenn irgendein Ausschlussbegriff vorkommt -> sofort verwerfen
    for word in exclude_words:
        rx = compile_keyword_pattern(word, case_sensitive)
        if rx.search(title_str) or (search_in_desc and rx.search(desc_str)) or rx.search(ocr_str):
            return False, f"Ausgeschlossen durch Kriterium: '{word}'"

    # Alle definierten Suchbegriffe müssen irgendwo vorkommen (in Titel, Beschreibung oder Bild-Text)
    title_matches = []
    desc_matches = []
    ocr_matches = []

    for word in include_words:
        rx = compile_keyword_pattern(word, case_sensitive)
        in_title = bool(rx.search(title_str))
        in_desc = bool(rx.search(desc_str)) if search_in_desc else False
        in_ocr = bool(rx.search(ocr_str))

        if not (in_title or in_desc or in_ocr):
            # Sobald auch nur EIN definierter Suchbegriff fehlt -> KEIN Treffer!
            return False, f"Fehlender Suchbegriff: '{word}'"

        if in_title:
            m = rx.search(title_str)
            title_matches.append(m.group(0) if m else word)
        elif in_desc:
            m = rx.search(desc_str)
            matched_term = m.group(0) if m else word
            if m:
                s_start = max(0, m.start() - 15)
                s_end = min(len(desc_str), m.end() + 20)
                snip = desc_str[s_start:s_end].replace("\n", " ").strip()
                prefix_dot = "..." if s_start > 0 else ""
                suffix_dot = "..." if s_end < len(desc_str) else ""
                desc_matches.append(f"'{matched_term}' ({prefix_dot}{snip}{suffix_dot})")
            else:
                desc_matches.append(f"'{matched_term}'")
        elif in_ocr:
            m = rx.search(ocr_str)
            ocr_matches.append(f"'{m.group(0) if m else word}'")

    sections = []
    if title_matches:
        terms_str = ", ".join(repr(w) for w in title_matches)
        sections.append(f"Titel ({terms_str})")
    if desc_matches:
        sections.append(f"Beschreibung: {', '.join(desc_matches)}")
    if ocr_matches:
        sections.append(f"Bild-Text: {', '.join(ocr_matches)}")

    location_str = " • ".join(sections)
    return True, f"Treffer in: {location_str}" if location_str else "Treffer durch Kriterien"

def parse_articles_from_soup(soup: BeautifulSoup) -> List[Dict[str, Any]]:
    """Extrahiert Inserate aus dem HTML von Kleinanzeigen (unterstützt modernes und älteres Layout)."""
    articles = soup.find_all("article", attrs={"data-adid": True})
    if not articles:
        articles = soup.find_all("article", class_="aditem")
    if not articles:
        articles = soup.find_all("li", class_="ad-listitem")

    results = []

    for item in articles:
        try:
            adid = item.get("data-adid")
            if not adid:
                link_elem = item.find("a", href=re.compile(r"/s-anzeige/"))
                if link_elem:
                    m = re.search(r"/(\d+)-", link_elem.get("href", ""))
                    adid = m.group(1) if m else None
            if not adid:
                continue

            rel_url = item.get("data-href") or ""
            if not rel_url:
                a_elem = item.find("a", href=re.compile(r"/s-anzeige/"))
                if a_elem:
                    rel_url = a_elem.get("href", "")
            full_url = BASE_URL + rel_url if rel_url.startswith("/") else rel_url

            ld_data = {}
            ld_script = item.find("script", type="application/ld+json")
            if ld_script and ld_script.string:
                try:
                    ld_data = json.loads(ld_script.string)
                except Exception:
                    pass

            title = ld_data.get("title") or ""
            if not title:
                t_elem = item.find("h3") or item.find("h2") or item.find("a", class_=re.compile("ellipsis"))
                title = t_elem.get_text(strip=True) if t_elem else ""
            if not title:
                continue

            thumbnail = ld_data.get("contentUrl") or ""
            if not thumbnail:
                img_elem = item.find("img")
                if img_elem:
                    thumbnail = img_elem.get("src") or img_elem.get("data-src") or ""

            short_desc = ld_data.get("description") or ""
            if not short_desc:
                desc_elem = item.select_one(".aditem-main--middle--description") or item.find("p")
                short_desc = desc_elem.get_text(strip=True) if desc_elem else ""

            price_text = ""
            p_elem = item.find("p", class_=re.compile(r"text-title3|price"))
            if p_elem:
                price_text = p_elem.get_text(strip=True)
            if not price_text:
                m_price = re.search(r"(\d+(?:[.]\d+)*(?:,\d+)?\s*€(?:\s*VB)?)", item.get_text())
                if m_price:
                    price_text = m_price.group(1)
                elif "zu verschenken" in item.get_text().lower():
                    price_text = "Zu verschenken"
                elif "vb" in item.get_text().lower():
                    price_text = "VB"
            numeric_price = parse_price(price_text)

            item_text = item.get_text().lower()
            shipping_possible = "versand" in item_text

            location_str = ""
            loc_match = re.search(r"\b(\d{5}\s+[A-Za-zÄÖÜäöüß\s\-\/]+)", item.get_text())
            if loc_match:
                location_str = loc_match.group(1).split("\n")[0].strip()
            if not location_str:
                loc_elem = item.select_one(".aditem-main--top--left")
                if loc_elem:
                    location_str = loc_elem.get_text(separator=" ", strip=True)

            # Datum der Anzeige ermitteln
            published_date = ""
            date_elem = item.select_one(".aditem-main--top--right")
            if date_elem:
                published_date = date_elem.get_text(strip=True)
            if not published_date:
                m_date = re.search(r"\b(Heute,\s*\d{1,2}:\d{2}|Gestern,\s*\d{1,2}:\d{2}|\d{1,2}\.\d{1,2}\.\d{2,4})\b", item.get_text())
                if m_date:
                    published_date = m_date.group(1).strip()

            is_reserved = (
                "reserviert" in title.lower()
                or bool(item.select_one(".simpletag, .badge")) and "reserviert" in item_text
            )

            results.append({
                "adid": str(adid),
                "title": title,
                "price_text": price_text,
                "numeric_price": numeric_price,
                "shipping_possible": shipping_possible,
                "location": location_str,
                "thumbnail": thumbnail,
                "url": full_url,
                "description": short_desc,
                "published_date": published_date,
                "is_reserved": is_reserved
            })
        except Exception as e:
            logger.warning(f"Fehler beim Parsen eines Inserats: {e}")
            continue

    return results

def scrape_search(
    search: Dict[str, Any],
    on_ad_found: Optional[Callable[[Dict[str, Any]], None]] = None,
    on_progress: Optional[Callable[[int, str, int, int], None]] = None
) -> List[Dict[str, Any]]:
    """Führt eine Suche auf Kleinanzeigen mit allen Such- & Ausschlussbegriffen durch."""
    terms = search.get("terms") or []
    include_terms = [t["text"].strip() for t in terms if t.get("type") == "include" and t.get("text", "").strip()]
    exclude_terms = [t["text"].strip() for t in terms if t.get("type") == "exclude" and t.get("text", "").strip()]

    if not include_terms and search.get("query"):
        include_terms = [search["query"].strip()]

    search_queries = _build_query_combinations(include_terms, max_combos=None)

    all_matched = {}
    total_queries = len(search_queries)
    platform_mode = (search.get("platform") or "both").lower()
    exclude_wanted = bool(search.get("exclude_wanted", False))
    allowed_countries = [str(c).strip().upper() for c in (search.get("countries") or ["DE"]) if str(c).strip()] or ["DE"]
    max_pages = max(1, min(10, int(search.get("max_pages") or 2)))
    http_session = requests.Session()
    http_session.headers.update(DEFAULT_HEADERS)

    # Kleinanzeigen.de abfragen, wenn DE ausgewählt ist (oder eine deutsche PLZ angegeben wurde)
    if platform_mode in ("kleinanzeigen", "both") and ("DE" in allowed_countries or bool((search.get("postal_code") or "").strip())):
        for q_idx, query_term in enumerate(search_queries, 1):
            parsed_items = []
            for page_num in range(1, max_pages + 1):
                url = build_search_url_for_query(
                    query=query_term,
                    min_price=search.get("min_price"),
                    max_price=search.get("max_price"),
                    postal_code=search.get("postal_code", ""),
                    radius=search.get("radius", 0),
                    page=page_num,
                    exclude_wanted=exclude_wanted
                )
                logger.info(f"Suche '{search.get('name')}' - Abruf Begriff '{query_term}' (Seite {page_num}): {url}")
                if on_progress:
                    display_q = f"'{query_term}'" if query_term else search.get("name", "Suchauftrag")
                    if total_queries > 1:
                        on_progress(10 + int(15 * (q_idx - 1) / total_queries), f"Frage Kleinanzeigen ab ({q_idx}/{total_queries}): {display_q} (Seite {page_num})...", len(all_matched), 0)
                    else:
                        on_progress(10, f"Frage Kleinanzeigen ab: {display_q} (Seite {page_num})...", len(all_matched), 0)

                try:
                    resp = http_session.get(url, headers=DEFAULT_HEADERS, timeout=12)
                    if resp.status_code != 200:
                        logger.warning(f"Kleinanzeigen antwortete mit Status {resp.status_code} für '{query_term}' Seite {page_num}")
                        break

                    soup = BeautifulSoup(resp.text, "html.parser")
                    page_items = parse_articles_from_soup(soup)
                    logger.info(f"Gefundene Anzeigen auf Seite {page_num} für '{query_term}': {len(page_items)}")
                    parsed_items.extend(page_items)
                    if len(page_items) < 15:
                        break
                except Exception as e:
                    logger.error(f"Fehler bei Anfrage an Kleinanzeigen für '{query_term}' Seite {page_num}: {e}")
                    break

            total_items = len(parsed_items)
            if on_progress:
                on_progress(25, f"{total_items} Inserate auf Kleinanzeigen geladen. Prüfe Kriterien...", len(all_matched), total_items)

            for idx, ad in enumerate(parsed_items, 1):
                adid = ad["adid"]
                if adid in all_matched:
                    continue

                pct = 25 + int((idx / max(1, total_items)) * 50)
                if on_progress:
                    on_progress(pct, f"Prüfe Inserat {idx} von {total_items}...", len(all_matched), total_items)

                # Preis-Filter
                min_p = search.get("min_price")
                max_p = search.get("max_price")
                num_p = ad["numeric_price"]
                if num_p is not None:
                    if min_p is not None and str(min_p).strip() != "" and num_p < float(min_p):
                        continue
                    if max_p is not None and str(max_p).strip() != "" and num_p > float(max_p):
                        continue

                # Länder-Filter prüfen
                detected_country = detect_ad_country(
                    ad.get("location", ""),
                    default_country="DE",
                    price_text=ad.get("price_text", "")
                )
                if detected_country not in allowed_countries:
                    continue

                # Versand-Filter
                shipping_pref = search.get("shipping_type", "all")
                if shipping_pref == "shipping_only" and not ad["shipping_possible"]:
                    continue
                if shipping_pref == "pickup_only" and ad["shipping_possible"]:
                    continue

                full_description = ad["description"]
                all_images = [ad["thumbnail"]] if ad["thumbnail"] else []
                ocr_text = ""

                # 1. Schnelle Vorprüfung mit den bereits vorhandenen Daten der Suchergebnisseite
                is_match, reason = matches_keywords(
                    search_criteria=search,
                    title=ad["title"],
                    description=full_description,
                    ocr_text="",
                    matched_term=query_term
                )

                # 2. Falls durch Ausschlusskriterium im Titel/Text verworfen -> sofort überspringen
                if not is_match and "Ausgeschlossen" in reason:
                    continue

                published_date = ad.get("published_date", "")
                is_reserved = bool(ad.get("is_reserved", False))

                # 3. Detailseite abrufen, falls noch kein Treffer ODER Ausschlussbegriffe existieren
                #    und die Kurzbeschreibung gekürzt ist (verhindert Übersehen von Ausschlusswörtern im Volltext)
                snippet_truncated = (not full_description) or full_description.endswith("...") or len(full_description) < 160
                need_details_for_exclude = bool(is_match and exclude_terms and search.get("search_in_description") and snippet_truncated)
                if (not is_match or need_details_for_exclude) and search.get("search_in_description") and ad["url"]:
                    det = fetch_ad_details_extended(ad["url"], DEFAULT_HEADERS, session=http_session)
                    if det["is_online"] is False:
                        continue
                    if det["is_reserved"]:
                        is_reserved = True
                    if det["description"]:
                        full_description = det["description"]
                    if det["images"]:
                        all_images = det["images"]
                    if det["published_date"]:
                        published_date = det["published_date"]
                    is_match, reason = matches_keywords(
                        search_criteria=search,
                        title=ad["title"],
                        description=full_description,
                        ocr_text="",
                        matched_term=query_term
                    )

                # 4. Falls immer noch kein Treffer, aber Foto-Texterkennung aktiv ist -> OCR ausführen
                if not is_match and "Ausgeschlossen" not in reason and search.get("ocr_images") and all_images:
                    ocr_text = analyze_listing_images(all_images, max_images=3)
                    is_match, reason = matches_keywords(
                        search_criteria=search,
                        title=ad["title"],
                        description=full_description,
                        ocr_text=ocr_text,
                        matched_term=query_term
                    )

                if not is_match:
                    continue

                ad_item = {
                    "search_id": search["id"],
                    "kleinanzeigen_id": str(adid),
                    "platform": "kleinanzeigen",
                    "title": ad["title"],
                    "price": ad["price_text"],
                    "price_num": ad["numeric_price"],
                    "location": ad["location"],
                    "shipping_possible": ad["shipping_possible"],
                    "url": ad["url"],
                    "thumbnail_url": ad["thumbnail"] or (all_images[0] if all_images else ""),
                    "images": all_images,
                    "description": full_description,
                    "ocr_text": ocr_text,
                    "match_reason": reason,
                    "status": "new",
                    "search_name": search.get("name"),
                    "published_date": published_date,
                    "is_reserved": is_reserved,
                    "country": detected_country
                }
                all_matched[adid] = ad_item

                # Sofort an Callback übergeben (Streaming in die Datenbank)
                if on_ad_found:
                    try:
                        on_ad_found(ad_item)
                    except Exception as e_cb:
                        logger.warning(f"Fehler in on_ad_found Callback: {e_cb}")

            if len(search_queries) > 1:
                time.sleep(random.uniform(0.35, 0.75))

    # Facebook Marketplace Suche (für jedes ausgewählte Suchland)
    if platform_mode in ("facebook", "both"):
        if on_progress:
            on_progress(80, f"Durchsuche Facebook Marketplace ({', '.join(allowed_countries)}) für '{search.get('name')}'...", len(all_matched), 0)
        fb_cookie = get_setting("facebook_session_cookie", "")
        for country_code in allowed_countries:
            country_cfg = SUPPORTED_COUNTRIES.get(country_code, {"name": country_code, "fb_slug": "category"})
            fb_slug = country_cfg["fb_slug"]
            for q_idx, query_term in enumerate(search_queries, 1):
                try:
                    fb_items = scrape_facebook_marketplace(
                        query=query_term,
                        min_price=search.get("min_price"),
                        max_price=search.get("max_price"),
                        postal_code=search.get("postal_code", "") if country_code == "DE" else "",
                        session_cookie=fb_cookie,
                        max_items=30,
                        location_slug=fb_slug
                    )
                    logger.info(f"Facebook Marketplace ({country_code}) lieferte {len(fb_items)} Inserate für '{query_term}'")
                    for fb_ad in fb_items:
                        raw_fbid = str(fb_ad["adid"])
                        adid = raw_fbid if raw_fbid.startswith("fb_") else f"fb_{raw_fbid}"
                        if adid in all_matched:
                            continue

                        # Länder- & Währungsprüfung (filtert z. B. US-Dollar-Inserate bei DE-Suche aus)
                        detected_fb_country = detect_ad_country(
                            location=fb_ad.get("location", ""),
                            default_country=country_code,
                            price_text=fb_ad.get("price_text", ""),
                            currency=fb_ad.get("currency", ""),
                            country_hint=fb_ad.get("country_hint", "")
                        )
                        if detected_fb_country not in allowed_countries:
                            continue

                        # Preis-Filter
                        min_p = search.get("min_price")
                        max_p = search.get("max_price")
                        num_p = fb_ad.get("numeric_price")
                        if num_p is not None:
                            if min_p is not None and str(min_p).strip() != "" and num_p < float(min_p):
                                continue
                            if max_p is not None and str(max_p).strip() != "" and num_p > float(max_p):
                                continue

                        # Keyword-Filter
                        is_match, reason = matches_keywords(
                            search_criteria=search,
                            title=fb_ad["title"],
                            description=fb_ad.get("description", ""),
                            ocr_text="",
                            matched_term=query_term
                        )
                        if not is_match:
                            continue

                        all_imgs = fb_ad.get("images") or ([fb_ad["thumbnail"]] if fb_ad.get("thumbnail") else [])
                        ad_item = {
                            "search_id": search["id"],
                            "kleinanzeigen_id": str(adid),
                            "platform": "facebook",
                            "title": fb_ad["title"],
                            "price": fb_ad["price_text"],
                            "price_num": fb_ad["numeric_price"],
                            "location": fb_ad.get("location") or country_cfg["name"],
                            "shipping_possible": False,
                            "url": fb_ad["url"],
                            "thumbnail_url": fb_ad.get("thumbnail") or (all_imgs[0] if all_imgs else ""),
                            "images": all_imgs,
                            "description": fb_ad.get("description", ""),
                            "ocr_text": "",
                            "match_reason": reason,
                            "status": "new",
                            "search_name": search.get("name"),
                            "published_date": "",
                            "country": detected_fb_country
                        }
                        all_matched[adid] = ad_item

                        if on_ad_found:
                            try:
                                on_ad_found(ad_item)
                            except Exception as e_cb:
                                logger.warning(f"Fehler in on_ad_found Callback (Facebook): {e_cb}")
                except Exception as efb:
                    logger.error(f"Fehler bei Facebook Marketplace Suche ({country_code}) für '{query_term}': {efb}")

    if on_progress:
        on_progress(100, f"Suchlauf abgeschlossen: {len(all_matched)} Treffer gefunden.", len(all_matched), len(all_matched))

    return list(all_matched.values())


# --- Beispielanzeigen analysieren -> Suchauftrag automatisch befüllen ---

_EXAMPLE_STOPWORDS = {
    "und", "oder", "mit", "für", "fuer", "von", "aus", "der", "die", "das", "ein", "eine",
    "einen", "einem", "einer", "in", "im", "am", "an", "auf", "zu", "zum", "zur", "bei",
    "wie", "neu", "neuwertig", "top", "sehr", "gut", "guter", "gute", "gutes", "zustand",
    "verkaufe", "biete", "suche", "abzugeben", "inkl", "inklusive", "ovp", "original",
    "gebraucht", "funktioniert", "funktionsfähig", "funktionstüchtig", "vb", "festpreis",
    "preis", "versand", "abholung", "nur", "auch", "noch", "ohne", "sehr", "schöne",
    "schöner", "schönes", "super", "toll", "tolle", "rar", "selten", "komplett", "set",
    "stück", "stk", "ca", "euro", "eur", "anzeige", "artikel", "ware", "privat", "garantie",
    "rechnung", "kauf", "gekauft", "wenig", "genutzt", "benutzt", "kaum", "fast"
}


def analyze_example_ads(
    urls: List[str],
    ai_settings: Optional[Dict[str, str]] = None
) -> Dict[str, Any]:
    """
    Lädt eine oder mehrere Beispielanzeigen (Kleinanzeigen-Links) und extrahiert daraus
    einen fertigen Vorschlag für einen Suchauftrag (Name, Such- & Ausschlussbegriffe,
    Preisrahmen, Versandoption, PLZ). Nutzt konfigurierte KI falls vorhanden, sonst Heuristik.
    """
    clean_urls = []
    for u in (urls or []):
        u = str(u).strip()
        if u and u.startswith("http") and u not in clean_urls:
            clean_urls.append(u)
    clean_urls = clean_urls[:5]

    if not clean_urls:
        return {"success": False, "error": "Bitte mindestens einen gültigen Kleinanzeigen-Link angeben."}

    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    fetched_ads = []

    for u in clean_urls:
        det = fetch_ad_details_extended(u, DEFAULT_HEADERS, session=session)
        if det.get("title") or det.get("description"):
            fetched_ads.append({**det, "url": u})

    if not fetched_ads:
        return {
            "success": False,
            "error": "Die angegebenen Beispielanzeigen konnten nicht geladen werden (evtl. gelöscht oder ungültiger Link)."
        }

    prices = [a["price_num"] for a in fetched_ads if a.get("price_num") is not None and a["price_num"] > 0]
    min_price = max(0, int(round((min(prices) * 0.65) / 5.0) * 5)) if prices else None
    max_price = int(round((max(prices) * 1.25) / 5.0) * 5) if prices else None
    if min_price is not None and max_price is not None and max_price <= min_price:
        max_price = min_price + 20

    all_shipping = all(a.get("shipping_possible") for a in fetched_ads)
    shipping_type = "all"

    # 1. Optional: KI-gestützte Extraktion wenn Provider konfiguriert
    ai_settings = ai_settings or {}
    provider = (ai_settings.get("ai_provider") or "").strip().lower()
    api_key = (ai_settings.get("ai_api_key") or "").strip()
    if provider and provider not in ("heuristic", "none", "aus") and (api_key or provider == "ollama"):
        try:
            from app.ai_engine import call_llm_api
            ads_summary = []
            for idx, ad in enumerate(fetched_ads, 1):
                ads_summary.append(
                    f"Anzeige {idx}:\n"
                    f"- Titel: {ad.get('title', '')}\n"
                    f"- Preis: {ad.get('price_text', '')}\n"
                    f"- Kategorien: {', '.join(ad.get('categories') or [])}\n"
                    f"- Details: {json.dumps(ad.get('details') or {}, ensure_ascii=False)}\n"
                    f"- Beschreibung: {(ad.get('description') or '')[:350]}"
                )
            prompt = (
                "Analysiere folgende Beispielanzeigen und erstelle optimale Suchkriterien für KleinanzeigenRadar.\n"
                "Alle 'include'-Begriffe werden mit UND verknüpft; innerhalb eines Begriffs ist ODER mit '|' möglich, "
                "und '*' dient als Wildcard für Wortteile (z. B. *16*GB).\n"
                "Antworte AUSSCHLIESSLICH mit gültigem JSON im Format:\n"
                '{"name": "Kurzer Suchname", "terms": [{"text": "Begriff1", "type": "include"}, {"text": "defekt | bastler", "type": "exclude"}], '
                '"min_price": 100, "max_price": 300}\n\n'
                + "\n\n".join(ads_summary)
            )
            llm_out = call_llm_api(
                provider=provider,
                api_key=api_key,
                model=ai_settings.get("ai_model", ""),
                prompt=prompt,
                system_prompt="Du extrahierst präzise Suchkriterien für Kleinanzeigen als reines JSON ohne Markdown.",
                ollama_url=ai_settings.get("ai_ollama_url", "http://localhost:11434")
            )
            if llm_out:
                m_json = re.search(r"\{.*\}", llm_out, re.DOTALL)
                if m_json:
                    parsed = json.loads(m_json.group(0))
                    if isinstance(parsed.get("terms"), list) and parsed["terms"]:
                        return {
                            "success": True,
                            "source": provider,
                            "analyzed_count": len(fetched_ads),
                            "name": parsed.get("name") or fetched_ads[0].get("title", "Neuer Suchauftrag")[:50],
                            "terms": parsed["terms"],
                            "min_price": parsed.get("min_price", min_price),
                            "max_price": parsed.get("max_price", max_price),
                            "shipping_type": shipping_type,
                            "examples": [{"title": a.get("title"), "price": a.get("price_text"), "categories": a.get("categories", [])} for a in fetched_ads]
                        }
        except Exception as e_llm:
            logger.warning(f"KI-Analyse für Beispielanzeigen fehlgeschlagen, nutze Heuristik: {e_llm}")

    # 2. Robuste Heuristik (funktioniert immer ohne API-Key)
    from collections import Counter
    doc_freq: Counter = Counter()
    total_freq: Counter = Counter()
    original_case: Dict[str, str] = {}

    priority_detail_keys = ("marke", "hersteller", "modell", "typ", "art", "größe", "groesse", "farbe")
    detail_terms = []

    for ad in fetched_ads:
        seen_in_ad = set()
        raw_tokens = re.findall(r"[A-Za-zÄÖÜäöüß0-9]+(?:-[A-Za-zÄÖÜäöüß0-9]+)?", ad.get("title") or "")
        for tok in raw_tokens:
            low = tok.lower()
            if len(low) < 2 or low in _EXAMPLE_STOPWORDS:
                continue
            if low.isdigit() and len(low) < 3:
                continue
            if low not in original_case:
                original_case[low] = tok
            total_freq[low] += 1
            if low not in seen_in_ad:
                seen_in_ad.add(low)
                doc_freq[low] += 1

        for dk, dv in (ad.get("details") or {}).items():
            if any(pk in dk.lower() for pk in priority_detail_keys):
                dv_clean = dv.strip()
                if dv_clean and dv_clean.lower() not in _EXAMPLE_STOPWORDS and len(dv_clean) <= 30:
                    detail_terms.append(dv_clean)

    terms: List[Dict[str, str]] = []
    added_low = set()

    if len(fetched_ads) > 1:
        # Gemeinsame Begriffe über mindestens 50 % der Beispielanzeigen
        min_docs = max(2, (len(fetched_ads) + 1) // 2)
        common = [w for w, cnt in doc_freq.most_common() if cnt >= min_docs]
        for w in common[:4]:
            terms.append({"text": original_case[w], "type": "include"})
            added_low.add(w)

        # Falls keine gemeinsamen Wörter gefunden: häufigste Varianten per ODER (|) bündeln
        if not terms:
            top_alts = [original_case[w] for w, _ in total_freq.most_common(3)]
            if top_alts:
                terms.append({"text": " | ".join(top_alts), "type": "include"})
    else:
        # Einzelne Beispielanzeige: Top 2-3 aussagekräftige Begriffe aus Titel + Details
        for w, _ in total_freq.most_common(3):
            terms.append({"text": original_case[w], "type": "include"})
            added_low.add(w)
        for dt in detail_terms:
            if dt.lower() not in added_low and len(terms) < 4:
                if not any(dt.lower() in t_item["text"].lower() for t_item in terms):
                    terms.append({"text": dt, "type": "include"})
                    added_low.add(dt.lower())

    # Standard-Ausschluss ergänzen, sofern keine Beispielanzeige selbst defekt ist
    all_titles_low = " ".join((a.get("title") or "").lower() for a in fetched_ads)
    if "defekt" not in all_titles_low and "bastler" not in all_titles_low:
        terms.append({"text": "*defekt* | bastler", "type": "exclude"})

    # Suchname generieren
    inc_texts = [t["text"] for t in terms if t["type"] == "include"]
    if inc_texts:
        suggested_name = " ".join(inc_texts[:3])[:60]
    else:
        suggested_name = (fetched_ads[0].get("title") or "Neuer Suchauftrag")[:60]

    return {
        "success": True,
        "source": "heuristic",
        "analyzed_count": len(fetched_ads),
        "name": suggested_name,
        "terms": terms,
        "min_price": min_price,
        "max_price": max_price,
        "shipping_type": shipping_type,
        "shipping_detected_all": all_shipping,
        "examples": [
            {
                "title": a.get("title"),
                "price": a.get("price_text"),
                "categories": a.get("categories", []),
                "details": a.get("details", {})
            }
            for a in fetched_ads
        ]
    }

