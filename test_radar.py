import sys
import time
import unittest
from app.database import (
    init_db,
    create_search,
    get_all_searches,
    get_search,
    update_search,
    delete_search,
    save_result,
    get_results,
    update_result_status,
    mark_all_results_as_read,
    get_stats,
    save_settings,
    get_settings
)
from app.scraper import matches_keywords, build_search_url, parse_price
from app.updater import check_for_github_update

class TestKleinanzeigenRadar(unittest.TestCase):
    def setUp(self):
        init_db()

    def test_price_parsing(self):
        self.assertEqual(parse_price("120 € VB"), 120.0)
        self.assertEqual(parse_price("1.250 €"), 1250.0)
        self.assertEqual(parse_price("Zu verschenken"), 0.0)
        self.assertEqual(parse_price("35,50 €"), 35.5)

    def test_clean_slug(self):
        from app.scraper import clean_slug
        self.assertEqual(clean_slug("Dell Latitude"), "dell-latitude")
        self.assertEqual(clean_slug("Lenovo T480s (14 Zoll)"), "lenovo-t480s-14-zoll")
        self.assertEqual(clean_slug("Große Käufe"), "grosse-kaeufe")

    def test_search_url_building(self):
        search = {
            "query": "Macbook",
            "postal_code": "10115",
            "radius": 20,
            "min_price": 200,
            "max_price": 800
        }
        url = build_search_url(search)
        self.assertIn("preis:200:800", url)
        self.assertIn("10115/umkreis:20", url)
        self.assertIn("macbook", url)
        self.assertTrue(url.startswith("https://www.kleinanzeigen.de/s-"))

    def test_keyword_matching(self):
        # 1. Matching in description
        search = {
            "keywords": "M1, 16GB",
            "case_sensitive": False,
            "search_in_description": True
        }
        matched, reason = matches_keywords(
            search,
            title="Apple Laptop Top Zustand",
            description="Verkaufe mein MacBook mit M1 Chip und 16GB RAM.",
            ocr_text=""
        )
        self.assertTrue(matched)
        self.assertIn("Beschreibung", reason)

        # 2. Matching in OCR Text (from photos)
        search_ocr = {
            "keywords": "A2337",
            "case_sensitive": False,
            "search_in_description": False
        }
        matched_ocr, reason_ocr = matches_keywords(
            search_ocr,
            title="MacBook Laptop",
            description="Verkaufe Laptop",
            ocr_text="Model No: A2337 EMC 3598"
        )
        self.assertTrue(matched_ocr)
        self.assertIn("Bild-Text", reason_ocr)

        # 3. Negative keyword exclusion
        search_neg = {
            "keywords": "MacBook, -defekt",
            "case_sensitive": False,
            "search_in_description": True
        }
        matched_neg, reason_neg = matches_keywords(
            search_neg,
            title="MacBook Pro",
            description="Leider defekt, für Bastler",
            ocr_text=""
        )
        self.assertFalse(matched_neg)
        self.assertIn("Ausgeschlossen", reason_neg)

        # 4. Case sensitivity
        search_case = {
            "keywords": "PRO",
            "case_sensitive": True,
            "search_in_description": True
        }
        matched_case_no, _ = matches_keywords(search_case, "MacBook pro", "", "")
        self.assertFalse(matched_case_no)

        matched_case_yes, _ = matches_keywords(search_case, "MacBook PRO", "", "")
        self.assertTrue(matched_case_yes)

    def test_database_crud(self):
        from app.database import clear_results
        # Search CRUD
        s_id = create_search({
            "name": "Test Search",
            "query": "Thinkpad",
            "keywords": "T480",
            "min_price": 100,
            "max_price": 300,
            "postal_code": "50667",
            "radius": 30,
            "shipping_type": "shipping_only"
        })
        self.assertIsNotNone(s_id)

        s = get_search(s_id)
        self.assertEqual(s["name"], "Test Search")
        self.assertEqual(s["query"], "Thinkpad")
        self.assertTrue(len(s.get("terms", [])) >= 1)
        self.assertTrue("created_at_formatted" in s)
        self.assertTrue("last_run_formatted" in s)
        self.assertIn("Uhr", s["created_at_formatted"])

        pfx = f"test_{int(time.time()*1000)}"
        # Result creation
        res_id = save_result({
            "search_id": s_id,
            "kleinanzeigen_id": f"{pfx}_9999",
            "title": "Lenovo Thinkpad T480 i5 16GB",
            "price": "180 €",
            "price_num": 180.0,
            "location": "50667 Köln",
            "shipping_possible": True,
            "url": "https://www.kleinanzeigen.de/s-anzeige/test/9999",
            "thumbnail_url": "",
            "images": ["https://img.kleinanzeigen.de/1.jpg"],
            "description": "Schönes Thinkpad",
            "ocr_text": "Model: T480",
            "match_reason": "Treffer in Titel"
        })
        self.assertIsNotNone(res_id)

        # Duplicate check
        dup_id = save_result({
            "search_id": s_id,
            "kleinanzeigen_id": f"{pfx}_9999",
            "title": "Lenovo Thinkpad T480 i5 16GB",
            "url": "https://www.kleinanzeigen.de/s-anzeige/test/9999"
        })
        self.assertIsNone(dup_id, "Duplicate ads should return None")

        # Second result for sort testing
        res_id2 = save_result({
            "search_id": s_id,
            "kleinanzeigen_id": f"{pfx}_8888",
            "title": "Lenovo Thinkpad T480s 8GB",
            "price": "90 €",
            "price_num": 90.0,
            "location": "50667 Köln",
            "shipping_possible": True,
            "url": "https://www.kleinanzeigen.de/s-anzeige/test/8888",
            "description": "Top Zustand",
            "match_reason": "Treffer in Titel"
        })
        self.assertIsNotNone(res_id2)

        # Get results with sort_by
        results_asc = get_results(search_id=s_id, sort_by="price_asc")
        self.assertEqual(results_asc[0]["price_num"], 90.0)
        self.assertEqual(results_asc[1]["price_num"], 180.0)

        results_desc = get_results(search_id=s_id, sort_by="price_desc")
        self.assertEqual(results_desc[0]["price_num"], 180.0)
        self.assertEqual(results_desc[1]["price_num"], 90.0)

        # Test clear_results
        clear_results(search_id=s_id)
        results_after_clear = get_results(search_id=s_id)
        self.assertEqual(len(results_after_clear), 0)

        # Recreate result for remaining checks
        res_id3 = save_result({
            "search_id": s_id,
            "kleinanzeigen_id": f"{pfx}_7777",
            "title": "Lenovo Thinkpad T480 i7",
            "price": "220 €",
            "price_num": 220.0,
            "url": "https://www.kleinanzeigen.de/s-anzeige/test/7777"
        })
        # Status update
        update_result_status(res_id3, "starred")
        results_starred = get_results(search_id=s_id, status="starred")
        self.assertEqual(len(results_starred), 1)

        # Stats
        stats = get_stats()
        self.assertGreaterEqual(stats["total_searches"], 1)
        self.assertGreaterEqual(stats["starred_results"], 1)

        # Settings
        save_settings({"telegram_chat_id": "12345678"})
        settings = get_settings()
        self.assertEqual(settings.get("telegram_chat_id"), "12345678")

        # Cleanup
        delete_search(s_id)
        self.assertIsNone(get_search(s_id))

    def test_strict_and_keyword_matching(self):
        # All positive keywords must be present somewhere across title, description, or OCR
        search = {
            "keywords": "Dell, Latitude, 3510",
            "case_sensitive": False,
            "search_in_description": True,
            "ocr_images": True
        }
        # 1. All present (Dell & Latitude in title, 3510 in desc) -> MATCH
        matched, reason = matches_keywords(
            search,
            title="Dell Latitude Notebook",
            description="Modell 3510 mit Intel i5",
            ocr_text=""
        )
        self.assertTrue(matched)

        # 2. One missing (3510 missing everywhere) -> REJECT
        matched_missing, reason_missing = matches_keywords(
            search,
            title="Dell Latitude Notebook",
            description="Modell 5400 mit Intel i5",
            ocr_text=""
        )
        self.assertFalse(matched_missing)
        self.assertIn("3510", reason_missing)

        # 3. One in OCR text (Dell & Latitude in title, 3510 found by OCR on photo) -> MATCH
        matched_ocr, reason_ocr = matches_keywords(
            search,
            title="Dell Latitude Notebook",
            description="Guter Zustand, siehe Typenschild",
            ocr_text="Service Tag 12345 Latitude 3510 Regulatory"
        )
        self.assertTrue(matched_ocr)

        # 4. Exclude keyword present -> REJECT
        search_neg = {
            "keywords": "Dell, Latitude, -defekt",
            "case_sensitive": False,
            "search_in_description": True,
            "ocr_images": False
        }
        matched_neg, reason_neg = matches_keywords(
            search_neg,
            title="Dell Latitude Laptop defekt",
            description="Geht nicht an",
            ocr_text=""
        )
        self.assertFalse(matched_neg)
        self.assertIn("Ausgeschlossen", reason_neg)

        # 5. Wildcard matching inside words (*15* vs 15 vs 15*)
        search_wildcard = {
            "terms": [
                {"text": "Latitude", "type": "include"},
                {"text": "*15*", "type": "include"}
            ],
            "case_sensitive": False,
            "search_in_description": True
        }
        # Matches '15Zoll' inside title
        m1, _ = matches_keywords(search_wildcard, "Dell Latitude 15Zoll", "", "")
        self.assertTrue(m1)

        # Matches 'XPS15' inside title
        m2, _ = matches_keywords(search_wildcard, "Dell Latitude XPS15", "", "")
        self.assertTrue(m2)

        # Exact word '15' does NOT match '15Zoll' or '2015'
        search_exact = {
            "terms": [
                {"text": "Latitude", "type": "include"},
                {"text": "15", "type": "include"}
            ],
            "case_sensitive": False,
            "search_in_description": True
        }
        m3, _ = matches_keywords(search_exact, "Dell Latitude 15Zoll", "", "")
        self.assertFalse(m3)
        m4, _ = matches_keywords(search_exact, "Dell Latitude 15 Zoll", "", "")
        self.assertTrue(m4)

        # Prefix wildcard '15*' matches '15Zoll' but not 'XPS15'
        search_prefix = {
            "terms": [
                {"text": "Latitude", "type": "include"},
                {"text": "15*", "type": "include"}
            ],
            "case_sensitive": False,
            "search_in_description": True
        }
        m5, _ = matches_keywords(search_prefix, "Dell Latitude 15Zoll", "", "")
        self.assertTrue(m5)
        m6, _ = matches_keywords(search_prefix, "Dell Latitude XPS15", "", "")
        self.assertFalse(m6)

        # Wildcard exclusion (-*defekt* excludes 'Teildefekt')
        search_wild_ex = {
            "terms": [
                {"text": "Latitude", "type": "include"},
                {"text": "*defekt*", "type": "exclude"}
            ],
            "case_sensitive": False,
            "search_in_description": True
        }
        m7, _ = matches_keywords(search_wild_ex, "Dell Latitude", "Teildefekt fuer Bastler", "")
        self.assertFalse(m7)

        # Flexible sub-word / unit matching (*16*GB matches 16GB, 16 GB, RAM: 16 GB)
        search_unit_wild = {
            "terms": [
                {"text": "Lenovo", "type": "include"},
                {"text": "*16*GB", "type": "include"}
            ],
            "case_sensitive": False,
            "search_in_description": True
        }
        m8, _ = matches_keywords(search_unit_wild, "Lenovo T480 16GB", "", "")
        self.assertTrue(m8)
        m9, _ = matches_keywords(search_unit_wild, "Lenovo T480", "Ausstattung: 16 GB Arbeitsspeicher", "")
        self.assertTrue(m9)
        m10, _ = matches_keywords(search_unit_wild, "Lenovo T480", "RAM: 16 GB DDR4", "")
        self.assertTrue(m10)
        m11, _ = matches_keywords(search_unit_wild, "Lenovo T480 8GB RAM", "", "")
        self.assertFalse(m11)

        # Automatic space tolerance between numbers and units (16GB matches 16 GB)
        search_unit_norm = {
            "terms": [
                {"text": "Lenovo", "type": "include"},
                {"text": "16GB", "type": "include"}
            ],
            "case_sensitive": False,
            "search_in_description": True
        }
        m12, _ = matches_keywords(search_unit_norm, "Lenovo Laptop 16 GB", "", "")
        self.assertTrue(m12)

        # Screen size matching: 15*" or 15" matches 15,6 Zoll, 15 Zoll, 15", 15,6", 15-Zoll, 15 inch
        search_screen = {
            "terms": [
                {"text": "Laptop", "type": "include"},
                {"text": '15*"', "type": "include"}
            ],
            "case_sensitive": False,
            "search_in_description": True
        }
        m13, _ = matches_keywords(search_screen, "Laptop 15,6 Zoll 16GB", "", "")
        self.assertTrue(m13)
        m14, _ = matches_keywords(search_screen, "Laptop 15 Zoll", "", "")
        self.assertTrue(m14)
        m15, _ = matches_keywords(search_screen, "Laptop 15,6\"", "", "")
        self.assertTrue(m15)
        m16, _ = matches_keywords(search_screen, "Dell Latitude 15-Zoll", "Top Laptop", "")
        self.assertTrue(m16)

        # Synonym matching: Laptop matches Notebook
        search_synonym = {
            "terms": [
                {"text": "Laptop", "type": "include"}
            ],
            "case_sensitive": False,
            "search_in_description": True
        }
        m17, _ = matches_keywords(search_synonym, "Gebrauchtes Notebook", "", "")
        self.assertTrue(m17)

        # ODER-Syntax (|) Tests:
        # 1. Beliebige Gegenstände: Sofa | Couch
        search_or_furniture = {
            "terms": [
                {"text": "Sofa | Couch", "type": "include"}
            ],
            "case_sensitive": False,
            "search_in_description": True
        }
        m18, r18 = matches_keywords(search_or_furniture, "Gemütliches Sofa in Berlin", "", "")
        self.assertTrue(m18)
        self.assertIn("Sofa", r18)
        m19, r19 = matches_keywords(search_or_furniture, "Schöne Couch abzugeben", "", "")
        self.assertTrue(m19)
        self.assertIn("Couch", r19)
        m20, _ = matches_keywords(search_or_furniture, "Küchentisch aus Holz", "", "")
        self.assertFalse(m20)

        # ODER mit Wildcard: Sofa | *couch* findet auch Eckcouch
        search_or_wild = {
            "terms": [
                {"text": "Sofa | *couch*", "type": "include"}
            ],
            "case_sensitive": False,
            "search_in_description": True
        }
        m_wild, r_wild = matches_keywords(search_or_wild, "Schöne Eckcouch abzugeben", "", "")
        self.assertTrue(m_wild)
        self.assertIn("couch", r_wild.lower())

        # 2. Kombination: ODER-Begriff UND Einheitenbegriff
        search_or_combo = {
            "terms": [
                {"text": "Laptop | Notebook", "type": "include"},
                {"text": "*16*GB", "type": "include"}
            ],
            "case_sensitive": False,
            "search_in_description": True
        }
        m21, _ = matches_keywords(search_or_combo, "HP Laptop 16GB RAM", "", "")
        self.assertTrue(m21)
        m22, _ = matches_keywords(search_or_combo, "Dell Notebook 16 GB", "", "")
        self.assertTrue(m22)
        m23, _ = matches_keywords(search_or_combo, "Dell Notebook 8 GB", "", "")
        self.assertFalse(m23)  # Fehlt 16GB

        # 3. Ausschluss mit ODER: defekt | schaden
        search_or_exclude = {
            "terms": [
                {"text": "Laptop", "type": "include"},
                {"text": "defekt | schaden", "type": "exclude"}
            ],
            "case_sensitive": False,
            "search_in_description": True
        }
        m24, _ = matches_keywords(search_or_exclude, "Laptop voll funktionsfähig", "", "")
        self.assertTrue(m24)
        m25, _ = matches_keywords(search_or_exclude, "Laptop leider defekt", "", "")
        self.assertFalse(m25)
        m26, _ = matches_keywords(search_or_exclude, "Laptop mit Schaden", "", "")
        self.assertFalse(m26)

        # Ausschluss mit ODER und Wildcard: defekt | *schaden* schließt auch Gehäuseschaden aus
        search_or_exclude_wild = {
            "terms": [
                {"text": "Laptop", "type": "include"},
                {"text": "defekt | *schaden*", "type": "exclude"}
            ],
            "case_sensitive": False,
            "search_in_description": True
        }
        m27, _ = matches_keywords(search_or_exclude_wild, "Laptop mit Gehäuseschaden", "", "")
        self.assertFalse(m27)

    def test_search_url_pagination(self):
        from app.scraper import build_search_url_for_query
        url_p1 = build_search_url_for_query("Laptop", max_price=250, page=1)
        self.assertNotIn("seite:", url_p1)
        url_p2 = build_search_url_for_query("Laptop", max_price=250, page=2)
        self.assertIn("seite:2", url_p2)
        self.assertIn("preis::250", url_p2)

    def test_search_queries_with_or_syntax(self):
        from app.scraper import fetch_live_result_count
        # Test that OR in preview count splits and queries both alternatives
        # (Mocking build_search_url_for_query isn't needed, but testing that | doesn't crash)
        count = fetch_live_result_count("Laptop | Notebook", max_price=250)
        self.assertIsInstance(count, int)

    def test_scan_progress_tracking(self):
        from app.watcher import get_scan_progress, set_scan_progress
        # Default empty progress
        prog = get_scan_progress(99999)
        self.assertFalse(prog["is_scanning"])
        self.assertEqual(prog["progress"], 100)

        # Set progress
        set_scan_progress(99999, 50, "Prüfe Anzeige 5 von 10...", is_scanning=True, found_count=2)
        prog_updated = get_scan_progress(99999)
        self.assertTrue(prog_updated["is_scanning"])
        self.assertEqual(prog_updated["progress"], 50)
        self.assertEqual(prog_updated["found_count"], 2)
        self.assertIn("5 von 10", prog_updated["status"])

    def test_relative_time_formatting(self):
        from app.database import format_relative_time
        self.assertEqual(format_relative_time("Heute, 14:30"), "Heute, 14:30")
        self.assertEqual(format_relative_time("Gestern, 09:15"), "Gestern, 09:15")
        self.assertEqual(format_relative_time(""), "")

    def test_price_history_and_reduction(self):
        s_id = create_search({
            "name": "Price Reduction Test",
            "query": "Thinkpad",
            "keywords": "T480",
            "shipping_type": "all"
        })
        ad_key = f"test_price_drop_{time.time()}"
        # 1. Erste Speicherung mit 200 €
        r1_id = save_result({
            "search_id": s_id,
            "kleinanzeigen_id": ad_key,
            "title": "Lenovo ThinkPad T480 Top",
            "price": "200 €",
            "price_num": 200.0,
            "url": f"https://www.kleinanzeigen.de/s-anzeige/test/{ad_key}",
            "published_date": "Heute, 10:00"
        })
        self.assertIsNotNone(r1_id)

        # 2. Zweite Speicherung (Preissenkung auf 160 €)
        r2_id = save_result({
            "search_id": s_id,
            "kleinanzeigen_id": ad_key,
            "title": "Lenovo ThinkPad T480 Top",
            "price": "160 €",
            "price_num": 160.0,
            "url": f"https://www.kleinanzeigen.de/s-anzeige/test/{ad_key}",
            "published_date": "Heute, 10:00"
        })
        self.assertIsNone(r2_id)  # Duplikate liefern None zurück

        # 3. Prüfe Ergebnisse über get_results
        results = get_results(search_id=s_id)
        self.assertEqual(len(results), 1)
        r = results[0]
        self.assertEqual(r["price"], "160 €")
        self.assertTrue(r["price_reduced"])
        self.assertEqual(r["old_price"], "200 €")
        self.assertEqual(r["price_diff"], "-40 € (-20%)")
        self.assertGreaterEqual(len(r["price_history"]), 2)
        self.assertEqual(r["price_history"][0]["price_text"], "200 €")
        self.assertEqual(r["price_history"][1]["price_text"], "160 €")

        delete_search(s_id)

    def test_match_reason_snippets(self):
        search = {
            "keywords": "Thinkpad, 16GB",
            "case_sensitive": False,
            "search_in_description": True
        }
        matched, reason = matches_keywords(
            search,
            title="Lenovo Thinkpad T480",
            description="Ausstattung: Intel Core i5, 16GB RAM und 512GB SSD.",
            ocr_text=""
        )
        self.assertTrue(matched)
        self.assertIn("Titel ('Thinkpad')", reason)
        self.assertIn("Beschreibung: '16GB'", reason)

    def test_updater_module(self):
        from app.config import VERSION
        self.assertEqual(VERSION, "0.5.4")
        update_info = check_for_github_update()
        self.assertIn("current_version", update_info)
        self.assertEqual(update_info["current_version"], "0.5.4")

    def test_multi_pipe_or_syntax(self):
        search = {
            "keywords": "Thinkpad, T480 | T490 | T14",
            "case_sensitive": False,
            "search_in_description": True
        }
        # Matches T480
        m1, _ = matches_keywords(search, title="Lenovo Thinkpad T480", description="", ocr_text="")
        self.assertTrue(m1)

        # Matches T490
        m2, _ = matches_keywords(search, title="Lenovo Thinkpad T490", description="", ocr_text="")
        self.assertTrue(m2)

        # Matches T14
        m3, _ = matches_keywords(search, title="Lenovo Thinkpad T14 Gen 2", description="", ocr_text="")
        self.assertTrue(m3)

        # Does not match X280
        m4, _ = matches_keywords(search, title="Lenovo Thinkpad X280", description="", ocr_text="")
        self.assertFalse(m4)

    def test_recheck_and_notes_persistence(self):
        from app.database import (
            create_search,
            save_result,
            get_results,
            update_result_notes,
            update_result_status,
            recheck_existing_results_for_search
        )
        s_id = create_search({
            "name": "Recheck Test",
            "query": "Laptop",
            "keywords": "i7, 16GB",
            "min_price": 100,
            "max_price": 500,
            "search_in_description": True
        })

        uid1 = f"rec_1_{time.time()}"
        uid2 = f"rec_2_{time.time()}"
        r1_id = save_result({
            "search_id": s_id,
            "kleinanzeigen_id": uid1,
            "title": "Laptop i7 16GB RAM",
            "price": "300 €",
            "price_num": 300.0,
            "location": "Berlin",
            "url": "https://kleinanzeigen.de/rec1",
            "description": "Top Zustand",
            "ocr_text": "",
            "match_reason": "Treffer"
        })
        r2_id = save_result({
            "search_id": s_id,
            "kleinanzeigen_id": uid2,
            "title": "Laptop i3 4GB RAM",
            "price": "150 €",
            "price_num": 150.0,
            "location": "Hamburg",
            "url": "https://kleinanzeigen.de/rec2",
            "description": "Einfaches Notebook",
            "ocr_text": "",
            "match_reason": "Treffer"
        })

        # Set note and star on r1
        update_result_notes(r1_id, "Wichtig: Akku fast neu")
        update_result_status(r1_id, "starred")

        # Update search criteria: must have "i7"
        stats = recheck_existing_results_for_search(s_id)
        self.assertEqual(stats["kept"], 1)
        self.assertEqual(stats["removed"], 1)

        remaining = get_results(search_id=s_id)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["id"], r1_id)
        self.assertEqual(remaining[0]["notes"], "Wichtig: Akku fast neu")
        self.assertEqual(remaining[0]["status"], "starred")

    def test_ai_engine_heuristics(self):
        from app.ai_engine import evaluate_deal_score, evaluate_safety_risk, generate_negotiation_reply

        # Test deal score
        deal = evaluate_deal_score(
            title="Apple MacBook Air M1 8GB 256GB",
            price=250.0,
            description="MacBook Air M1 in gutem Zustand mit OVP und Ladekabel.",
            max_budget=400.0
        )
        self.assertIn("score", deal)
        self.assertGreaterEqual(deal["score"], 0)
        self.assertLessEqual(deal["score"], 100)
        self.assertIn("verdict", deal)

        # Test safety score with scam phrase
        safety_scam = evaluate_safety_risk(
            title="iPhone 15 Pro neu versiegelt",
            price=200.0,
            description="Verkauf nur mit Zahlung per PayPal Freunde und Familie oder Gutscheinkarten."
        )
        self.assertIn("risk_level", safety_scam)
        self.assertIn(safety_scam["risk_level"], ["mittel", "hoch"])
        self.assertGreater(len(safety_scam.get("flags", [])), 0)

        # Test negotiation generator
        neg = generate_negotiation_reply(
            title="Sony WH-1000XM4 Kopfhörer",
            current_price=150.0,
            description="Kopfhörer OVP",
            target_price=120.0,
            style="freundlich",
            stop_condition="abbrechen wenn unter 110",
            ai_settings={"ai_provider": "heuristic"}
        )
        self.assertIn("reply_text", neg)
        self.assertTrue(len(neg["reply_text"]) > 10)
        self.assertIn("120", neg["reply_text"])

    def test_facebook_scraper_basics(self):
        from app.facebook_scraper import build_fb_search_url, parse_fb_price

        url = build_fb_search_url(
            query="Gartenmoebel",
            min_price=50,
            max_price=200,
            location_slug="berlin"
        )
        self.assertIn("marketplace", url)
        self.assertIn("minPrice=50", url)
        self.assertIn("maxPrice=200", url)

        self.assertEqual(parse_fb_price("80 €"), 80.0)
        self.assertEqual(parse_fb_price("Kostenlos"), 0.0)
        self.assertEqual(parse_fb_price("€ 1.250"), 1250.0)

    def test_offline_detection_and_filtering(self):
        from app.database import (
            mark_result_offline,
            mark_result_online,
            get_liveness_candidates,
            update_result_notes,
            get_result_by_id
        )
        s_id = create_search({
            "name": "Offline Check Test",
            "query": "Thinkpad",
            "keywords": "T480"
        })
        pfx = f"off_{int(time.time()*1000)}"
        r_new = save_result({
            "search_id": s_id,
            "kleinanzeigen_id": f"{pfx}_1",
            "title": "Ungesehenes Inserat",
            "price": "150 €",
            "price_num": 150.0,
            "url": f"https://www.kleinanzeigen.de/s-anzeige/test/{pfx}_1"
        })
        r_star = save_result({
            "search_id": s_id,
            "kleinanzeigen_id": f"{pfx}_2",
            "title": "Gemerktes Inserat",
            "price": "200 €",
            "price_num": 200.0,
            "url": f"https://www.kleinanzeigen.de/s-anzeige/test/{pfx}_2"
        })
        r_note = save_result({
            "search_id": s_id,
            "kleinanzeigen_id": f"{pfx}_3",
            "title": "Inserat mit Notiz",
            "price": "220 €",
            "price_num": 220.0,
            "url": f"https://www.kleinanzeigen.de/s-anzeige/test/{pfx}_3"
        })
        update_result_status(r_star, "starred")
        update_result_notes(r_note, "Verkäufer angeschrieben")

        # Kandidaten-Ermittlung: wenn nur pfx_2 gesehen wurde, sind pfx_1 und pfx_3 Kandidaten
        cands = get_liveness_candidates(s_id, [f"{pfx}_2"])
        cand_ids = [c["kleinanzeigen_id"] for c in cands]
        self.assertIn(f"{pfx}_1", cand_ids)
        self.assertIn(f"{pfx}_3", cand_ids)
        self.assertNotIn(f"{pfx}_2", cand_ids)

        # Alle drei als offline markieren
        mark_result_offline(r_new)
        mark_result_offline(r_star)
        mark_result_offline(r_note)

        # Ungesehenes ('new') Offline-Inserat darf weder in 'new' noch in 'all' auftauchen!
        new_list = get_results(search_id=s_id, status="new")
        self.assertEqual(len(new_list), 0)

        all_list = get_results(search_id=s_id, status="all")
        all_ids = [r["id"] for r in all_list]
        self.assertNotIn(r_new, all_ids)
        self.assertIn(r_star, all_ids)
        self.assertIn(r_note, all_ids)

        # include_offline=True zeigt auch das ungesehene Offline-Inserat
        all_with_off = get_results(search_id=s_id, status="all", include_offline=True)
        self.assertEqual(len(all_with_off), 3)

        # Wieder online + reserviert markieren
        mark_result_online(r_new, is_reserved=True)
        refreshed = get_result_by_id(r_new)
        self.assertTrue(refreshed["is_online"])
        self.assertTrue(refreshed["is_reserved"])
        self.assertEqual(len(get_results(search_id=s_id, status="new")), 1)

        delete_search(s_id)

    def test_ad_page_status_analyzer(self):
        from unittest.mock import MagicMock
        from app.scraper import _analyze_ad_page_status

        def mk_resp(status_code=200, url="https://www.kleinanzeigen.de/s-anzeige/test/123", text=""):
            r = MagicMock()
            r.status_code = status_code
            r.url = url
            r.text = text
            return r

        # 404 -> offline
        st404 = _analyze_ad_page_status(mk_resp(status_code=404))
        self.assertIs(st404["is_online"], False)

        # 500 -> indeterminate (None), not falsely offline
        st500 = _analyze_ad_page_status(mk_resp(status_code=500))
        self.assertIsNone(st500["is_online"])

        # Redirect auf Übersicht -> offline
        st_redir = _analyze_ad_page_status(mk_resp(200, url="https://www.kleinanzeigen.de/s-notebooks/c278"))
        self.assertIs(st_redir["is_online"], False)

        # Gelöscht-Hinweis im HTML -> offline
        st_del = _analyze_ad_page_status(mk_resp(200, text="<html><body>Die gewünschte Anzeige ist nicht mehr verfügbar.</body></html>"))
        self.assertIs(st_del["is_online"], False)

        # Reserviert -> online + is_reserved=True
        st_res = _analyze_ad_page_status(mk_resp(200, text='<html><body><h1 id="viewad-title">Reserviert • Thinkpad T480</h1><p id="viewad-description-text">Guter Zustand</p></body></html>'))
        self.assertIs(st_res["is_online"], True)
        self.assertTrue(st_res["is_reserved"])

        # Normal online
        st_ok = _analyze_ad_page_status(mk_resp(200, text='<html><body><h1 id="viewad-title">Thinkpad T480</h1><p id="viewad-description-text">Top Zustand</p></body></html>'))
        self.assertIs(st_ok["is_online"], True)
        self.assertFalse(st_ok["is_reserved"])

    def test_same_ad_across_multiple_searches_and_dismissed_filter(self):
        s1 = create_search({"name": "Suche A", "query": "Laptop"})
        s2 = create_search({"name": "Suche B", "query": "Thinkpad"})
        shared_ad_id = f"shared_{int(time.time()*1000)}"

        r1 = save_result({
            "search_id": s1,
            "kleinanzeigen_id": shared_ad_id,
            "title": "Lenovo Thinkpad Laptop",
            "price": "300 €",
            "price_num": 300.0,
            "url": f"https://www.kleinanzeigen.de/s-anzeige/test/{shared_ad_id}"
        })
        r2 = save_result({
            "search_id": s2,
            "kleinanzeigen_id": shared_ad_id,
            "title": "Lenovo Thinkpad Laptop",
            "price": "300 €",
            "price_num": 300.0,
            "url": f"https://www.kleinanzeigen.de/s-anzeige/test/{shared_ad_id}"
        })
        self.assertIsNotNone(r1)
        self.assertIsNotNone(r2)
        self.assertNotEqual(r1, r2)

        # Dismissed Inserat darf unter status="all" nicht mehr erscheinen
        update_result_status(r1, "dismissed")
        self.assertEqual(len(get_results(search_id=s1, status="all")), 0)
        self.assertEqual(len(get_results(search_id=s1, status="dismissed")), 1)

        delete_search(s1)
        delete_search(s2)

    def test_pagination_and_price_drop_meta(self):
        from app.database import save_result_with_meta
        s_id = create_search({"name": "Pagination Test", "query": "Test"})
        pfx = f"pag_{int(time.time()*1000)}"
        for i in range(5):
            save_result({
                "search_id": s_id,
                "kleinanzeigen_id": f"{pfx}_{i}",
                "title": f"Artikel {i}",
                "price": f"{100 + i * 10} €",
                "price_num": float(100 + i * 10),
                "url": f"https://www.kleinanzeigen.de/s-anzeige/test/{pfx}_{i}"
            })
        page1 = get_results(search_id=s_id, limit=2, offset=0)
        page2 = get_results(search_id=s_id, limit=2, offset=2)
        self.assertEqual(len(page1), 2)
        self.assertEqual(len(page2), 2)
        self.assertNotEqual(page1[0]["id"], page2[0]["id"])

        # Preissenkung via save_result_with_meta
        meta = save_result_with_meta({
            "search_id": s_id,
            "kleinanzeigen_id": f"{pfx}_0",
            "title": "Artikel 0",
            "price": "80 €",
            "price_num": 80.0,
            "url": f"https://www.kleinanzeigen.de/s-anzeige/test/{pfx}_0"
        })
        self.assertFalse(meta["is_new"])
        self.assertTrue(meta["price_dropped"])
        self.assertEqual(meta["old_price"], "100 €")
        self.assertIn("-20%", meta["price_diff"])

        delete_search(s_id)

    def test_facebook_json_extraction_and_settings_masking(self):
        from unittest.mock import patch, MagicMock
        from app.facebook_scraper import scrape_facebook_marketplace
        from app.main import api_get_settings, api_save_settings
        from app.ai_engine import normalize_negotiation_style

        # 1. Facebook JSON extraction (regression test for seen_ids bug)
        fake_html = '''
        <html><body>
        <a href="/marketplace/item/123456789/">Link</a>
        <script type="application/json">
        {"data": {"marketplace_listing_title": "ThinkPad T480", "id": "123456789", "listing_price": {"formatted_amount": "250 €"}}}
        </script>
        </body></html>
        '''
        mock_resp = MagicMock(status_code=200, text=fake_html)
        with patch("requests.Session.get", return_value=mock_resp):
            items = scrape_facebook_marketplace("ThinkPad")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["adid"], "fb_123456789")
        self.assertEqual(items[0]["numeric_price"], 250.0)

        # 2. Settings secret masking
        old_settings = get_settings()
        try:
            api_save_settings({"email_smtp_password": "super-secret-password", "ai_api_key": "sk-test-key"})
            public_settings = api_get_settings()
            self.assertEqual(public_settings["email_smtp_password"], "")
            self.assertTrue(public_settings["email_smtp_password_masked"])
            self.assertEqual(public_settings["ai_api_key"], "")
            self.assertTrue(public_settings["ai_api_key_masked"])

            # Empty submission preserves stored secrets
            api_save_settings({"email_smtp_password": "", "ai_api_key": ""})
            stored = get_settings()
            self.assertEqual(stored["email_smtp_password"], "super-secret-password")
            self.assertEqual(stored["ai_api_key"], "sk-test-key")
        finally:
            save_settings(old_settings)

        # 3. AI style alias normalization
        self.assertEqual(normalize_negotiation_style("friendly"), "freundlich")
        self.assertEqual(normalize_negotiation_style("sachlich"), "sachlich")
        self.assertEqual(normalize_negotiation_style("unknown"), "freundlich")

    def test_deactivated_search_hidden_in_all_and_manual_radius(self):
        s_inactive = create_search({
            "name": "Inaktive Suche",
            "query": "Auto",
            "postal_code": "10115",
            "radius": 367,
            "is_active": False
        })
        s_obj = get_search(s_inactive)
        self.assertEqual(s_obj["radius"], 367)
        self.assertIn("10115/umkreis:367", build_search_url(s_obj))

        ad_id = f"inact_{int(time.time()*1000)}"
        r_id = save_result({
            "search_id": s_inactive,
            "kleinanzeigen_id": ad_id,
            "title": "Auto aus deaktivierter Suche",
            "price": "500 €",
            "price_num": 500.0,
            "url": f"https://www.kleinanzeigen.de/s-anzeige/test/{ad_id}"
        })
        self.assertIsNotNone(r_id)

        # Darf in globalem "Alle Treffer" und "Neu" NICHT erscheinen
        global_all_ids = [r["id"] for r in get_results(status="all", limit=500)]
        global_new_ids = [r["id"] for r in get_results(status="new", limit=500)]
        self.assertNotIn(r_id, global_all_ids)
        self.assertNotIn(r_id, global_new_ids)

        # Bei gezielter Auswahl des deaktivierten Suchauftrags aber sichtbar
        direct_ids = [r["id"] for r in get_results(search_id=s_inactive, status="all")]
        self.assertIn(r_id, direct_ids)

        delete_search(s_inactive)

    def test_rich_ad_extraction_and_seller_scam_radar(self):
        from bs4 import BeautifulSoup
        from datetime import datetime
        from app.scraper import _extract_ad_rich_fields
        from app.ai_engine import evaluate_safety_risk

        today_str = datetime.now().strftime("%d.%m.%Y")
        html = f"""
        <html><body>
          <a class="breadcrump-link">Kleinanzeigen</a>
          <a class="breadcrump-link">Elektronik</a>
          <a class="breadcrump-link">Notebooks</a>
          <h1 id="viewad-title">Lenovo ThinkPad T480</h1>
          <h2 id="viewad-price">280 € VB</h2>
          <span id="viewad-locality">10115 Berlin</span>
          <span class="boxedarticle--details--shipping">Versand möglich</span>
          <div id="viewad-details">
            <li class="addetailslist--detail">Marke<span class="addetailslist--detail--value">Lenovo</span></li>
            <li class="addetailslist--detail">Zustand<span class="addetailslist--detail--value">Sehr Gut</span></li>
          </div>
          <div id="viewad-configuration">
            <span class="checktag">16 GB RAM</span>
            <span class="checktag">SSD</span>
          </div>
          <div id="viewad-profile-box">
            <div class="userprofile-vip"><a href="/s-bestandsliste.html?userId=987654">Max M.</a></div>
            <span>Privater Nutzer</span>
            <span>Aktiv seit {today_str}</span>
            <span class="userbadges-profile-badge">TOP Zufriedenheit</span>
          </div>
          <span id="viewad-cntr-num">142</span>
        </body></html>
        """
        soup = BeautifulSoup(html, "html.parser")
        rich = _extract_ad_rich_fields(soup, "https://www.kleinanzeigen.de/s-anzeige/thinkpad/123456-278-3352")
        self.assertEqual(rich["title"], "Lenovo ThinkPad T480")
        self.assertTrue(rich["negotiable"])
        self.assertEqual(rich["postal_code"], "10115")
        self.assertTrue(rich["shipping_possible"])
        self.assertEqual(rich["categories"], ["Elektronik", "Notebooks"])
        self.assertEqual(rich["details"]["Marke"], "Lenovo")
        self.assertEqual(rich["details"]["Zustand"], "Sehr Gut")
        self.assertIn("16 GB RAM", rich["features"])
        self.assertEqual(rich["seller"]["name"], "Max M.")
        self.assertEqual(rich["seller"]["user_id"], "987654")
        self.assertEqual(rich["seller"]["since"], today_str)
        self.assertEqual(rich["views_count"], "142")

        # Neues Konto heute erstellt -> Scam-Radar erkennt Risiko-Flag
        safety = evaluate_safety_risk(
            title="Lenovo ThinkPad T480",
            price=280.0,
            description="Guter Zustand",
            seller_data=rich["seller"]
        )
        self.assertTrue(any("Sehr neues Verkäuferkonto" in f for f in safety["flags"]))

    def test_strict_and_live_preview_and_example_analyzer(self):
        from unittest.mock import patch, MagicMock
        from app.scraper import fetch_live_preview_stats, analyze_example_ads

        # 1. Strict UND preview: 3 Inserate auf Seite 1, nur 1 enthält Auto UND Sitz
        srp_html = """
        <html><body>
          <div id="srp-breadcrumb-summary">1 - 3 von 30 Ergebnissen</div>
          <article data-adid="1" data-href="/s-anzeige/a/1"><h3>Auto Ersatzteil Spiegel</h3><p>100 €</p><p class="aditem-main--middle--description">Spiegel rechts</p></article>
          <article data-adid="2" data-href="/s-anzeige/b/2"><h3>Büro Sitz schwarz</h3><p>80 €</p><p class="aditem-main--middle--description">Drehstuhl</p></article>
          <article data-adid="3" data-href="/s-anzeige/c/3"><h3>Auto Sitz Leder vorne</h3><p>120 €</p><p class="aditem-main--middle--description">Guter Zustand</p></article>
        </body></html>
        """
        with patch("requests.Session.get", return_value=MagicMock(status_code=200, text=srp_html)):
            stats = fetch_live_preview_stats(
                terms=[{"text": "Auto", "type": "include"}, {"text": "Sitz", "type": "include"}]
            )
        self.assertEqual(stats["page_total"], 3)
        self.assertEqual(stats["page_matched"], 1)
        self.assertLess(stats["estimated_strict"], 30)

        # 2. Example ad analyzer (2 Beispielanzeigen -> gemeinsame Begriffe + Preisrahmen)
        ad1 = {
            "title": "Lenovo ThinkPad T480 i5 16GB",
            "price_text": "200 €",
            "price_num": 200.0,
            "description": "Guter Zustand",
            "categories": ["Elektronik", "Notebooks"],
            "details": {"Marke": "Lenovo"},
            "shipping_possible": True
        }
        ad2 = {
            "title": "Lenovo ThinkPad T480 i7 16GB SSD",
            "price_text": "260 €",
            "price_num": 260.0,
            "description": "Top Laptop",
            "categories": ["Elektronik", "Notebooks"],
            "details": {"Marke": "Lenovo"},
            "shipping_possible": True
        }
        with patch("app.scraper.fetch_ad_details_extended", side_effect=[ad1, ad2]):
            res = analyze_example_ads([
                "https://www.kleinanzeigen.de/s-anzeige/ex1/111",
                "https://www.kleinanzeigen.de/s-anzeige/ex2/222"
            ])
        self.assertTrue(res["success"])
        self.assertEqual(res["analyzed_count"], 2)
        inc_texts = [t["text"].lower() for t in res["terms"] if t["type"] == "include"]
        self.assertIn("lenovo", inc_texts)
        self.assertIn("thinkpad", inc_texts)
        self.assertIn("t480", inc_texts)
        self.assertIsNotNone(res["min_price"])
        self.assertIsNotNone(res["max_price"])
        self.assertLess(res["min_price"], 200)
        self.assertGreater(res["max_price"], 260)

    def test_chat_messages_autopilot_and_ka_cookie_masking(self):
        from app.database import (
            add_chat_message,
            get_chat_messages,
            update_result_autopilot
        )
        from app.chat_sync import send_kleinanzeigen_message, run_autopilot_for_result
        from app.main import api_get_settings, api_save_settings

        # 1. Cookie fehlt -> sauberer Hinweis
        no_cookie = send_kleinanzeigen_message("https://www.kleinanzeigen.de/s-anzeige/x/1", "1", "Hallo", "")
        self.assertFalse(no_cookie["success"])
        self.assertTrue(no_cookie.get("requires_cookie"))

        # 2. Chat + KI-Autopilot im Entwurfs-Modus (require_confirm=True)
        s_id = create_search({"name": "Chat Test", "query": "Laptop"})
        ad_key = f"chat_{int(time.time()*1000)}"
        r_id = save_result({
            "search_id": s_id,
            "kleinanzeigen_id": ad_key,
            "title": "Dell XPS 13",
            "price": "300 €",
            "price_num": 300.0,
            "url": f"https://www.kleinanzeigen.de/s-anzeige/x/{ad_key}"
        })
        add_chat_message(r_id, "seller", "Hallo, für 270 € können wir reden.", sent_status="synced", external_message_id="ext_1")
        # Duplikat mit gleicher external_message_id wird ignoriert
        dup = add_chat_message(r_id, "seller", "Hallo, für 270 € können wir reden.", sent_status="synced", external_message_id="ext_1")
        self.assertIsNone(dup)

        update_result_autopilot(r_id, enabled=True, require_confirm=True, max_messages=3)
        ap = run_autopilot_for_result(r_id, "Hallo, für 270 € können wir reden.", ai_settings={"ai_provider": "heuristic"})
        self.assertTrue(ap["triggered"])
        self.assertEqual(ap["mode"], "draft")
        msgs = get_chat_messages(r_id)
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[1]["sender"], "assistant_draft")

        # 3. Kleinanzeigen Cookie Masking
        old_settings = get_settings()
        try:
            api_save_settings({"kleinanzeigen_session_cookie": "JSESSIONID=secret123"})
            pub = api_get_settings()
            self.assertEqual(pub["kleinanzeigen_session_cookie"], "")
            self.assertTrue(pub["kleinanzeigen_session_cookie_masked"])
        finally:
            save_settings(old_settings)

        delete_search(s_id)

    def test_unlimited_or_combinations_and_exclude_wanted(self):
        from app.scraper import _build_query_combinations, build_search_url_for_query

        # 1. Unlimitierte ODER-Kombinationen (9 Modelle -> alle 9 Queries erzeugt)
        nine_models = "Creality K2 Plus | Creality K2 Pro | Bambu H2D | Bambu H2S | Bambu H2C | CORE One L | Qidi Max4 | Qidi Max 4 | Kobra S1 Max"
        combos = _build_query_combinations([nine_models])
        self.assertEqual(len(combos), 9)
        self.assertIn("Kobra S1 Max", combos)
        self.assertIn("Qidi Max 4", combos)

        # 2. exclude_wanted in Kleinanzeigen-URL
        url_no_wanted = build_search_url_for_query("K2 Plus", exclude_wanted=True)
        self.assertIn("anzeige:angebote", url_no_wanted)
        url_with_wanted = build_search_url_for_query("K2 Plus", exclude_wanted=False)
        self.assertNotIn("anzeige:angebote", url_with_wanted)

        # 3. exclude_wanted im lokalen Keyword-Filter
        crit_excl = {"terms": [{"text": "K2 Plus", "type": "include"}], "exclude_wanted": True, "search_in_description": True}
        ok1, reason1 = matches_keywords(crit_excl, "Suche Creality K2 Plus", "Zahle gut", "")
        self.assertFalse(ok1)
        self.assertIn("Gesuch", reason1)

        ok2, _ = matches_keywords(crit_excl, "Creality K2 Plus", "Wir suchen diesen Drucker für unser Büro", "")
        self.assertFalse(ok2)

        ok3, _ = matches_keywords(crit_excl, "Creality K2 Plus Combo", "Top Zustand, wenig genutzt", "")
        self.assertTrue(ok3)

        # Mit exclude_wanted=False wird "Suche" zugelassen
        crit_allow = {"terms": [{"text": "K2 Plus", "type": "include"}], "exclude_wanted": False, "search_in_description": True}
        ok4, _ = matches_keywords(crit_allow, "Suche Creality K2 Plus", "", "")
        self.assertTrue(ok4)

        # 4. DB Persistenz von exclude_wanted
        s_id = create_search({"name": "Wanted Test", "query": "K2 Plus", "exclude_wanted": True})
        self.assertEqual(get_search(s_id)["exclude_wanted"], 1)
        update_search(s_id, {"name": "Wanted Test", "query": "K2 Plus", "exclude_wanted": False})
        self.assertEqual(get_search(s_id)["exclude_wanted"], 0)
        delete_search(s_id)

    def test_multi_country_selection_and_detection(self):
        from app.scraper import detect_ad_country
        from app.database import recheck_existing_results_for_search

        # 1. Standard ist nur Deutschland ["DE"]
        s_def = create_search({"name": "Default Country", "query": "K2 Plus"})
        self.assertEqual(get_search(s_def)["countries"], ["DE"])
        delete_search(s_def)

        # 2. Mehrere Länder speicherbar & aktualisierbar
        s_multi = create_search({"name": "DACH Search", "query": "K2 Plus", "countries": ["DE", "AT", "CH"]})
        self.assertEqual(get_search(s_multi)["countries"], ["DE", "AT", "CH"])

        # 3. Ländererkennung anhand Standort, Währung ($, £, CHF) & US-Bundesstaaten
        self.assertEqual(detect_ad_country("10115 Berlin", price_text="1.400 €"), "DE")
        self.assertEqual(detect_ad_country("A-1010 Wien"), "AT")
        self.assertEqual(detect_ad_country("8001 Zürich, Schweiz"), "CH")
        self.assertEqual(detect_ad_country("NL-1012 Amsterdam"), "NL")
        self.assertEqual(detect_ad_country("Warschau, Polen"), "PL")
        self.assertEqual(detect_ad_country("Montclair", price_text="1.400 $"), "US")
        self.assertEqual(detect_ad_country("Compton, CA", price_text="1.500 €"), "US")
        self.assertEqual(detect_ad_country("Reno", currency="USD"), "US")
        self.assertEqual(detect_ad_country("London", price_text="950 £"), "GB")
        self.assertEqual(detect_ad_country("Berlin", country_hint="US"), "US")

        # 4. Recheck entfernt Inserate aus abgewählten Ländern UND Alt-Inserate mit $-Preis
        pfx = f"ctry_{int(time.time()*1000)}"
        save_result({
            "search_id": s_multi,
            "kleinanzeigen_id": f"{pfx}_de",
            "title": "K2 Plus Berlin",
            "price": "900 €",
            "price_num": 900.0,
            "url": f"https://www.kleinanzeigen.de/s-anzeige/de/{pfx}_de",
            "country": "DE"
        })
        save_result({
            "search_id": s_multi,
            "kleinanzeigen_id": f"{pfx}_at",
            "title": "K2 Plus Wien",
            "price": "850 €",
            "price_num": 850.0,
            "url": f"https://www.facebook.com/marketplace/item/{pfx}_at/",
            "platform": "facebook",
            "country": "AT"
        })
        save_result({
            "search_id": s_multi,
            "kleinanzeigen_id": f"{pfx}_us_legacy",
            "title": "K2 Plus Montclair",
            "price": "1.400 $",
            "price_num": 1400.0,
            "location": "Montclair",
            "url": f"https://www.facebook.com/marketplace/item/{pfx}_us/",
            "platform": "facebook",
            "country": "DE"  # Simuliert Alt-Eintrag vor Update mit DEFAULT 'DE'
        })
        # Jetzt auf nur DE einschränken -> AT-Inserat UND US-Dollar-Inserat werden bereinigt
        update_search(s_multi, {"name": "DACH Search", "query": "K2 Plus", "countries": ["DE"]})
        rec = recheck_existing_results_for_search(s_multi)
        self.assertEqual(rec["kept"], 1)
        self.assertEqual(rec["removed"], 2)
        rem = get_results(search_id=s_multi)
        self.assertEqual(len(rem), 1)
        self.assertEqual(rem[0]["country"], "DE")

        delete_search(s_multi)

if __name__ == "__main__":
    unittest.main()

