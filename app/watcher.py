import time
import random
import threading
import logging
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, Set
import requests

from app.database import (
    get_all_searches,
    get_search,
    update_search_last_run,
    save_result_with_meta,
    mark_result_notified,
    get_liveness_candidates,
    mark_result_offline,
    mark_result_online,
    get_settings,
    get_stats
)
from app.scraper import scrape_search, check_ad_online_status, DEFAULT_HEADERS
from app.notifier import send_telegram_notification, send_email_notification

logger = logging.getLogger(__name__)

class SearchWatcher:
    def __init__(self):
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._run_guard = threading.Lock()
        self._running_search_ids: Set[int] = set()
        self.is_running = False
        self.current_running_search_id: Optional[int] = None
        self.scan_progress: Dict[int, Dict[str, Any]] = {}

    def get_scan_progress(self, search_id: int) -> Dict[str, Any]:
        """Liefert den aktuellen Fortschritt eines Suchauftrags."""
        if search_id in self.scan_progress:
            return self.scan_progress[search_id]
        return {
            "search_id": search_id,
            "is_scanning": self.current_running_search_id == search_id,
            "progress": 100 if self.current_running_search_id != search_id else 10,
            "step_text": "Bereit" if self.current_running_search_id != search_id else "Wird ausgeführt...",
            "status": "Bereit" if self.current_running_search_id != search_id else "Wird ausgeführt...",
            "found_count": 0,
            "total_ads": 0
        }

    def set_scan_progress(
        self,
        search_id: int,
        progress: Any = 0,
        step_text: str = "",
        is_scanning: bool = True,
        found_count: int = 0,
        total_ads: int = 0,
        **kwargs
    ):
        if isinstance(progress, bool):
            actual_is_scanning = progress
            actual_progress = step_text if isinstance(step_text, (int, float)) else 0
            actual_step_text = is_scanning if isinstance(is_scanning, str) else kwargs.get("step_text", "")
        else:
            actual_is_scanning = is_scanning
            actual_progress = progress
            actual_step_text = step_text

        self.scan_progress[search_id] = {
            "search_id": search_id,
            "is_scanning": bool(actual_is_scanning),
            "progress": min(100, max(0, int(actual_progress))),
            "step_text": str(actual_step_text),
            "status": str(actual_step_text),
            "found_count": int(found_count),
            "total_ads": int(total_ads),
            "updated_at": time.time()
        }

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self.is_running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        logger.info("KleinanzeigenRadar Hintergrund-Wächter gestartet.")

    def stop(self):
        self._stop_event.set()
        self.is_running = False

    def _run_loop(self):
        # Kurze Startverzögerung beim Booten
        time.sleep(3)
        cycle = 0
        while not self._stop_event.is_set():
            cycle += 1
            try:
                self._check_due_searches()
            except Exception as e:
                logger.error(f"Unerwarteter Fehler im Wächter-Zyklus: {e}")

            # Alle 2 Minuten aktive Kleinanzeigen-Chats synchronisieren (falls Cookie konfiguriert)
            if cycle % 2 == 0:
                try:
                    from app.chat_sync import sync_all_active_chats
                    sync_all_active_chats()
                except Exception as e_chat:
                    logger.debug(f"Fehler beim Hintergrund-Chat-Sync: {e_chat}")

            # Jede Minute prüfen, ob ein Suchauftrag fällig ist
            self._stop_event.wait(60)

    def _check_due_searches(self):
        searches = get_all_searches(active_only=True)
        now = datetime.now()
        stats = get_stats()
        has_zero_results = stats.get("total_results", 0) == 0

        for s in searches:
            if self._stop_event.is_set():
                break

            interval_min = s.get("interval_minutes") or 15
            last_run_str = s.get("last_run")

            is_due = False
            if not last_run_str or has_zero_results:
                is_due = True
            else:
                try:
                    last_run = datetime.fromisoformat(last_run_str)
                    if now - last_run >= timedelta(minutes=interval_min):
                        is_due = True
                except Exception:
                    is_due = True

            if is_due:
                self.execute_search_now(s["id"])

    def is_search_running(self, search_id: int) -> bool:
        with self._run_guard:
            return search_id in self._running_search_ids

    def execute_search_now(self, search_id: int):
        """Führt einen bestimmten Suchauftrag sofort aus, prüft Offline-Inserate und benachrichtigt bei Treffern/Preissenkungen."""
        with self._run_guard:
            if search_id in self._running_search_ids:
                logger.info(f"Suchauftrag {search_id} läuft bereits – überspringe Doppelausführung.")
                return
            self._running_search_ids.add(search_id)

        try:
            search = get_search(search_id)
            if not search:
                return

            self.current_running_search_id = search_id
            is_initial_scan = not bool(search.get("last_run"))
            silent_initial = bool(search.get("silent_initial_scan", 1))
            notify_price_drop = bool(search.get("notify_price_drop", 1))
            suppress_notifications = is_initial_scan and silent_initial

            logger.info(
                f"Führe Suche aus: '{search['name']}' (ID: {search_id})"
                + (" [Erstlauf still]" if suppress_notifications else "")
            )

            settings = get_settings()
            bot_token = settings.get("telegram_bot_token", "")
            chat_id = settings.get("telegram_chat_id", "")
            new_count = 0
            price_drop_count = 0
            found_total = 0
            seen_ad_ids: Set[str] = set()

            self.set_scan_progress(
                search_id=search_id,
                is_scanning=True,
                progress=5,
                step_text="Initialisiere Suchlauf...",
                found_count=0,
                total_ads=0
            )

            def handle_progress(pct: int, msg: str, found: int, total: int):
                # Skaliere Scraper-Fortschritt auf 5..85%, damit 85..100% für Offline-Prüfung bleiben
                scaled = min(85, max(5, int(pct * 0.85)))
                self.set_scan_progress(
                    search_id=search_id,
                    is_scanning=True,
                    progress=scaled,
                    step_text=msg,
                    found_count=found,
                    total_ads=total
                )

            def handle_ad_found(item: Dict[str, Any]):
                nonlocal new_count, price_drop_count, found_total
                found_total += 1
                seen_ad_ids.add(str(item["kleinanzeigen_id"]))

                meta = save_result_with_meta(item)
                res_id = meta.get("id")

                if meta.get("is_new") and res_id:
                    new_count += 1
                    logger.info(f"Neuer Treffer #{res_id}: {item['title']} ({item.get('price')})")
                    if not suppress_notifications:
                        tg_ok = False
                        mail_ok = False
                        if search.get("notify_telegram") and bot_token and chat_id:
                            tg_ok = send_telegram_notification(bot_token, chat_id, item)
                        if search.get("notify_email") and settings.get("email_smtp_host"):
                            mail_ok = send_email_notification(settings, item)
                        mark_result_notified(res_id, telegram=tg_ok, email=mail_ok)

                elif meta.get("price_dropped") and notify_price_drop and meta.get("status") != "dismissed":
                    price_drop_count += 1
                    logger.info(
                        f"Preissenkung bei #{res_id}: {item['title']} "
                        f"({meta['old_price']} -> {meta['new_price']}, {meta['price_diff']})"
                    )
                    drop_item = {
                        **item,
                        "is_price_drop": True,
                        "old_price": meta["old_price"],
                        "price_diff": meta["price_diff"]
                    }
                    if search.get("notify_telegram") and bot_token and chat_id:
                        send_telegram_notification(bot_token, chat_id, drop_item)
                    if search.get("notify_email") and settings.get("email_smtp_host"):
                        send_email_notification(settings, drop_item)

            try:
                results = scrape_search(
                    search=search,
                    on_ad_found=handle_ad_found,
                    on_progress=handle_progress
                )
                update_search_last_run(search_id)

                # Verfügbarkeitsprüfung (Liveness-Check) für nicht mehr gelistete Inserate
                offline_count = 0
                candidates = get_liveness_candidates(search_id, list(seen_ad_ids), limit=25)
                if candidates:
                    self.set_scan_progress(
                        search_id=search_id,
                        is_scanning=True,
                        progress=88,
                        step_text=f"Prüfe Verfügbarkeit von {len(candidates)} älteren Inseraten...",
                        found_count=len(results),
                        total_ads=len(results)
                    )
                    liveness_session = requests.Session()
                    liveness_session.headers.update(DEFAULT_HEADERS)
                    for c_idx, cand in enumerate(candidates, 1):
                        if self._stop_event.is_set():
                            break
                        status = check_ad_online_status(
                            cand["url"],
                            platform=cand.get("platform", "kleinanzeigen"),
                            session=liveness_session
                        )
                        if status["is_online"] is False:
                            mark_result_offline(cand["id"])
                            offline_count += 1
                            logger.info(f"Inserat #{cand['id']} als offline erkannt ({status['reason']}): {cand.get('title', '')}")
                        elif status["is_online"] is True:
                            mark_result_online(cand["id"], is_reserved=status.get("is_reserved", False))

                        pct_liveness = 88 + int((c_idx / max(1, len(candidates))) * 10)
                        self.set_scan_progress(
                            search_id=search_id,
                            is_scanning=True,
                            progress=pct_liveness,
                            step_text=f"Verfügbarkeitsprüfung {c_idx}/{len(candidates)} ({offline_count} offline)...",
                            found_count=len(results),
                            total_ads=len(results)
                        )
                        time.sleep(random.uniform(0.15, 0.35))

                summary_parts = [f"{len(results)} Treffer"]
                if new_count:
                    summary_parts.append(f"{new_count} neu")
                if price_drop_count:
                    summary_parts.append(f"{price_drop_count} reduziert")
                if offline_count:
                    summary_parts.append(f"{offline_count} offline bereinigt")

                self.set_scan_progress(
                    search_id=search_id,
                    is_scanning=False,
                    progress=100,
                    step_text=f"Suchlauf abgeschlossen: {', '.join(summary_parts)}.",
                    found_count=len(results),
                    total_ads=len(results)
                )
                logger.info(
                    f"Suche '{search['name']}' beendet. {len(results)} Treffer, "
                    f"{new_count} neu, {price_drop_count} reduziert, {offline_count} offline."
                )

            except Exception as e:
                logger.error(f"Fehler bei Ausführung von Suchauftrag {search_id}: {e}")
                self.set_scan_progress(
                    search_id=search_id,
                    is_scanning=False,
                    progress=100,
                    step_text=f"Fehler beim Suchlauf: {e}",
                    found_count=found_total,
                    total_ads=0
                )
        finally:
            with self._run_guard:
                self._running_search_ids.discard(search_id)
            if self.current_running_search_id == search_id:
                self.current_running_search_id = None

watcher_service = SearchWatcher()

def get_scan_progress(search_id: int) -> Dict[str, Any]:
    return watcher_service.get_scan_progress(search_id)

def set_scan_progress(
    search_id: int,
    progress: Any = 0,
    step_text: str = "",
    is_scanning: bool = True,
    found_count: int = 0,
    total_ads: int = 0,
    **kwargs
):
    watcher_service.set_scan_progress(
        search_id=search_id,
        progress=progress,
        step_text=step_text,
        is_scanning=is_scanning,
        found_count=found_count,
        total_ads=total_ads,
        **kwargs
    )
