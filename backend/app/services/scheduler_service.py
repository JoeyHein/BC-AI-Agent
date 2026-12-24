"""
Background Scheduler Service
Uses APScheduler to run periodic tasks like email monitoring
"""

import asyncio
import logging
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from datetime import datetime

from app.services.email_monitor import email_monitor
from app.db.database import SessionLocal

logger = logging.getLogger(__name__)


def vendor_ack_interval_minutes(raw) -> int:
    """Poll interval for Upwardor ack intake, clamped to 15–30 minutes."""
    try:
        minutes = int(raw or 20)
    except (TypeError, ValueError):
        minutes = 20
    return min(30, max(15, minutes))


class SchedulerService:
    """
    Manages background scheduled tasks
    """

    def __init__(self):
        """Initialize scheduler"""
        self.scheduler = BackgroundScheduler()
        self.is_running = False

    def start(self, email_check_interval_minutes: int = 15):
        """
        Start the background scheduler

        Args:
            email_check_interval_minutes: How often to check emails (default 15)
        """
        if self.is_running:
            logger.warning("Scheduler already running")
            return

        logger.info("=" * 80)
        logger.info("Starting Background Scheduler")
        logger.info("=" * 80)

        # Add email monitoring job
        self.scheduler.add_job(
            func=self._check_emails_job,
            trigger=IntervalTrigger(minutes=email_check_interval_minutes),
            id='email_monitor',
            name='Email Monitor - Check for new quote requests',
            replace_existing=True
        )

        logger.info(f"✓ Scheduled: Email monitoring every {email_check_interval_minutes} minutes")

        # Add catalog builder nightly sync (runs at 2 AM daily)
        self.scheduler.add_job(
            func=self._catalog_sync_job,
            trigger=IntervalTrigger(hours=24),
            id='catalog_builder',
            name='Catalog Builder - Nightly BC item sync',
            replace_existing=True
        )
        logger.info("✓ Scheduled: Catalog builder nightly sync")

        # Add inventory review agent (every 6 hours)
        self.scheduler.add_job(
            func=self._inventory_review_job,
            trigger=IntervalTrigger(hours=6),
            id='inventory_review',
            name='Inventory Review Agent - Stock analysis',
            replace_existing=True
        )
        logger.info("✓ Scheduled: Inventory review every 6 hours")

        # Add PO generation agent (every 12 hours)
        self.scheduler.add_job(
            func=self._po_generation_job,
            trigger=IntervalTrigger(hours=12),
            id='po_generation',
            name='PO Generation Agent - Draft purchase orders',
            replace_existing=True
        )
        logger.info("✓ Scheduled: PO generation every 12 hours")

        # Sales order sync — every 2 hours during business hours, Mon-Fri.
        # Skips overnight to avoid hammering BC when nobody's looking at the
        # Order Age Tracker.
        self.scheduler.add_job(
            func=self._sales_order_sync_job,
            trigger=CronTrigger(
                day_of_week='mon-fri',
                hour='8,10,12,14,16,18',
                minute=0,
                timezone='America/Edmonton',
            ),
            id='sales_order_sync',
            name='BC Sales Order Sync - Open orders for tracker',
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Sales order sync every 2 hours, 08:00-18:00 America/Edmonton (Mon-Fri)")

        # Order board — every 15 minutes through the work day. Reads BC and,
        # when Graph is configured, Joey's Sent Items and Inbox. Portal only.
        self.scheduler.add_job(
            func=self._order_board_sync_job,
            trigger=CronTrigger(
                day_of_week="mon-fri",
                hour="7-18",
                minute="*/15",
                timezone="America/Edmonton",
            ),
            id="order_board_sync",
            name="Order board sync — BC plus Outlook, portal only",
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Order board sync every 15 minutes, 07:00-18:45 America/Edmonton (Mon-Fri)")

        # Ack reminders once each weekday, after the morning board sync.
        # The flag defaults off, so this logs the emails and does not send them.
        self.scheduler.add_job(
            func=self._order_board_ack_reminder_job,
            trigger=CronTrigger(
                day_of_week="mon-fri",
                hour=8,
                minute=15,
                timezone="America/Edmonton",
            ),
            id="order_board_ack_reminder",
            name="Order board ack reminders — dry run unless enabled",
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Order board ack reminders at 08:15 America/Edmonton (Mon-Fri)")

        # Weekly-email send queue — fire portal-scheduled campaigns once due.
        # Mailchimp's native scheduling is paid; instead the /schedule endpoint
        # parks a built draft locally (status='scheduled') and this job sends it
        # with the free campaigns.send when its time arrives. Polls every minute.
        self.scheduler.add_job(
            func=self._email_send_queue_job,
            trigger=IntervalTrigger(minutes=1),
            id='email_send_queue',
            name='Email Send Queue - fire portal-scheduled campaigns',
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Email send queue check every minute")

        # Daily purchasing report — 07:00 America/Edmonton, Mon-Fri.
        self.scheduler.add_job(
            func=self._purchasing_report_job,
            trigger=CronTrigger(day_of_week='mon-fri', hour=7, minute=0, timezone='America/Edmonton'),
            id='purchasing_report',
            name='Daily Purchasing Report - shortfalls digest',
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Daily purchasing report 07:00 America/Edmonton (Mon-Fri)")

        # Daily planning workbook — 04:00 America/Edmonton, every day. Company-wide
        # planning source of truth (open SOs / POs / production / buy-per-SO /
        # timeline). Runs before the workday so it's ready first thing.
        self.scheduler.add_job(
            func=self._planning_workbook_job,
            trigger=CronTrigger(hour=4, minute=0, timezone='America/Edmonton'),
            id='planning_workbook',
            name='Daily Planning Workbook - open orders + timeline',
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Daily planning workbook 04:00 America/Edmonton")

        # Production schedule refresh — 04:30, 12:30, 16:30 America/Edmonton,
        # every day. Box-in/box-out SO tracking sheet + SO-PO Log, hand-edited
        # live in SharePoint; reads back existing edits before merging in BC.
        # The midday runs keep the SO-PO Log's "last changed" current.
        self.scheduler.add_job(
            func=self._production_schedule_job,
            trigger=CronTrigger(hour='4,12,16', minute=30, timezone='America/Edmonton'),
            id='production_schedule',
            name='Production Schedule - open SOs + SO-PO log',
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Production schedule refresh 04:30/12:30/16:30 America/Edmonton")

        # Draft supplier reminders and refresh the order tracker. Never sends.
        # Sending stays on POST /api/ops/messages/{id}/approve.
        self.scheduler.add_job(
            func=self._ops_tracker_job,
            trigger=CronTrigger(day_of_week='mon-fri', hour=7, minute=15, timezone='America/Edmonton'),
            id='ops_tracker',
            name='Order tracker - draft reminders, do not send',
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Order tracker draft refresh 07:15 America/Edmonton (Mon-Fri)")

        # Nightly auto-PO — 05:00 America/Edmonton, Mon-Fri. Runs after the 4:00
        # planning workbook / 4:30 production schedule and before the 7:00
        # purchasing digest, so the digest reports what was drafted overnight.
        # Default OFF — only runs when AppSettings 'auto_po_enabled' is true,
        # because it writes Draft POs into BC.
        self.scheduler.add_job(
            func=self._auto_po_job,
            trigger=CronTrigger(day_of_week='mon-fri', hour=5, minute=0, timezone='America/Edmonton'),
            id='auto_po',
            name='Nightly Auto-PO - draft POs for new preferred-vendor demand',
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Nightly auto-PO 05:00 America/Edmonton (Mon-Fri) [default OFF]")

        # AI invoice intake — every 30 minutes. Vendor invoices should reach
        # BC as Drafts promptly (purchasers work off them same-day), but the
        # mailbox isn't otherwise time-sensitive enough to warrant per-minute
        # polling like the weekly-email send queue.
        self.scheduler.add_job(
            func=self._invoice_intake_job,
            trigger=IntervalTrigger(minutes=30),
            id='invoice_intake',
            name='AI Invoice Intake - extract, match, create BC drafts',
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Invoice intake every 30 minutes")

        # Upwardor order-ack intake — same idea as invoice intake (poll, not
        # a Graph subscription). 15–30 minutes; default 20. No-op until
        # VENDOR_ACK_INTAKE_ENABLED is set. Watches joey@ and Finance@.
        from app.config import settings as _ack_settings
        ack_every = vendor_ack_interval_minutes(
            getattr(_ack_settings, "VENDOR_ACK_INTAKE_INTERVAL_MINUTES", 20)
        )
        self.scheduler.add_job(
            func=self._vendor_ack_intake_job,
            trigger=IntervalTrigger(minutes=ack_every),
            id='vendor_ack_intake',
            name='Upwardor order-ack intake — parse confirmations, write Vendor Order No.',
            replace_existing=True,
        )
        logger.info(f"✓ Scheduled: Upwardor order-ack intake every {ack_every} minutes")

        # Supplier expected-receipt dates. On unless
        # SUPPLIER_CONFIRM_INTAKE_ENABLED is set false. BC line dates stay
        # untouched until SUPPLIER_CONFIRM_BC_WRITE. Does not send email.
        self.scheduler.add_job(
            func=self._supplier_confirmation_job,
            trigger=IntervalTrigger(minutes=30),
            id="supplier_confirmation",
            name="Supplier confirmations — expected receipt dates, no email",
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Supplier confirmation intake every 30 minutes [on, BC write off]")

        # Packing slips for posted shipments. No-op until PACKING_SLIP_ENABLED.
        # Drafts only unless PACKING_SLIP_AUTO_SEND is on.
        self.scheduler.add_job(
            func=self._packing_slip_job,
            trigger=IntervalTrigger(minutes=30),
            id="packing_slips",
            name="Packing slips — queue drafts, do not auto-send",
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Packing slip queue every 30 minutes [default OFF]")

        # Weekly late-order customer drafts. Monday 07:30 America/Edmonton
        # (Mountain Time: UTC-7 in winter, UTC-6 in summer). Drafts only.
        # Sending stays on POST /api/ops/messages/{id}/approve.
        self.scheduler.add_job(
            func=self._weekly_late_updates_job,
            trigger=CronTrigger(
                day_of_week="mon",
                hour=7,
                minute=30,
                timezone="America/Edmonton",
            ),
            id="weekly_late_updates",
            name="Weekly late-order customer drafts — Monday 07:30 America/Edmonton, do not send",
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Weekly late-order drafts Monday 07:30 America/Edmonton (not sent)")

        # Shop TV shipping mail. No-op until incoming_email_matching is on.
        # Reads Graph and purchase orders. Does not write to Business Central.
        self.scheduler.add_job(
            func=self._shop_tv_incoming_mail_job,
            trigger=IntervalTrigger(minutes=20),
            id="shop_tv_incoming_mail",
            name="Shop TV incoming — match supplier ship notices, portal only",
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Shop TV incoming mail every 20 minutes [default OFF]")

        # KPI dashboard snapshot — 00:10 America/Edmonton, every day. The page
        # reads this row and does not call Business Central itself. 00:10 is
        # just after midnight so the Edmonton date has rolled. A missing
        # current month also gets one catch-up run after startup.
        self.scheduler.add_job(
            func=self._kpi_snapshot_job,
            trigger=CronTrigger(hour=0, minute=10, timezone="America/Edmonton"),
            id="kpi_snapshot",
            name="KPI dashboard snapshot — midnight America/Edmonton",
            replace_existing=True,
        )
        logger.info("✓ Scheduled: KPI dashboard snapshot 00:10 America/Edmonton")
        self._schedule_kpi_catchup()

        # Customer quote history — hourly through the work day, plus a nightly
        # full pass. Mirrors portal and staff BC sales quotes for the portal.
        self.scheduler.add_job(
            func=self._customer_quote_history_job,
            trigger=CronTrigger(
                hour="7-18",
                minute=20,
                timezone="America/Edmonton",
            ),
            id="customer_quote_history_hourly",
            name="Customer quote history — hourly BC sales quote mirror",
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Customer quote history hourly at :20, 07:20-18:20 America/Edmonton")
        self.scheduler.add_job(
            func=self._customer_quote_history_job,
            trigger=CronTrigger(hour=1, minute=40, timezone="America/Edmonton"),
            id="customer_quote_history_nightly",
            name="Customer quote history — nightly BC sales quote mirror",
            replace_existing=True,
        )
        logger.info("✓ Scheduled: Customer quote history nightly 01:40 America/Edmonton")

        # Start scheduler
        self.scheduler.start()
        self.is_running = True

        logger.info(f"✓ Scheduler started at {datetime.now()}")
        logger.info(f"✓ Next email check: {self._get_next_run_time('email_monitor')}")
        logger.info(f"✓ Next order sync: {self._get_next_run_time('sales_order_sync')}")
        logger.info("=" * 80)

        # Run first check immediately
        logger.info("Running initial email check...")
        self._check_emails_job()
        # NOTE: initial sales-order sync is invoked from main.lifespan via
        # `await bc_sync_service.sync_open_sales_orders_fast(...)` because
        # this method runs inside FastAPI's running event loop and asyncio
        # can't nest. The cron-scheduled firings of _sales_order_sync_job
        # run in BackgroundScheduler worker threads (no loop) so asyncio.run
        # works there.

    def stop(self):
        """Stop the scheduler"""
        if not self.is_running:
            logger.warning("Scheduler not running")
            return

        logger.info("Stopping scheduler...")
        self.scheduler.shutdown(wait=False)
        self.is_running = False
        logger.info("✓ Scheduler stopped")

    def _check_emails_job(self):
        """
        Job function that checks for new emails
        This is called by the scheduler
        """
        try:
            # Monitor all configured inboxes
            stats = email_monitor.monitor_inboxes(hours_back=1, max_emails_per_inbox=50)

            # Log summary
            if stats['quote_requests_parsed'] > 0:
                logger.info(f"Email check complete: {stats['quote_requests_parsed']} new quote(s) created")
            else:
                logger.info("Email check complete: No new quotes")

            # Log errors if any
            if stats['errors'] > 0:
                logger.warning(f"{stats['errors']} error(s) occurred during email check")

            try:
                from app.db.database import SessionLocal
                from app.services.quote_po_auto_convert import refresh_missed_purchase_orders
                check = SessionLocal()
                try:
                    refresh_missed_purchase_orders(check)
                finally:
                    check.close()
            except Exception:
                logger.exception("Missed purchase-order check failed")

        except Exception as e:
            logger.error(f"Critical error in email monitor job: {str(e)}", exc_info=True)

    def _catalog_sync_job(self):
        """Run catalog builder pipeline if enabled."""
        try:
            db = SessionLocal()
            from app.db.models import AppSettings
            setting = db.query(AppSettings).filter(AppSettings.setting_key == "catalog_builder_enabled").first()
            if not setting or not setting.setting_value:
                logger.info("Catalog builder disabled, skipping")
                db.close()
                return
            db.close()

            from app.services.catalog_builder_service import catalog_builder_service
            db = SessionLocal()
            stats = catalog_builder_service.run_pipeline(db)
            db.commit()
            logger.info(f"Catalog sync complete: {stats}")
        except Exception as e:
            logger.error(f"Catalog sync job failed: {e}", exc_info=True)
        finally:
            try:
                db.close()
            except Exception:
                pass

    def _inventory_review_job(self):
        """Run inventory review if enabled."""
        try:
            db = SessionLocal()
            from app.db.models import AppSettings
            setting = db.query(AppSettings).filter(AppSettings.setting_key == "inventory_agent_enabled").first()
            if not setting or not setting.setting_value:
                logger.info("Inventory review agent disabled, skipping")
                db.close()
                return
            db.close()

            from app.services.inventory_review_service import inventory_review_service
            db = SessionLocal()
            stats = inventory_review_service.run_review(db)
            db.commit()
            logger.info(f"Inventory review complete: {stats}")
        except Exception as e:
            logger.error(f"Inventory review job failed: {e}", exc_info=True)
        finally:
            try:
                db.close()
            except Exception:
                pass

    def _po_generation_job(self):
        """Run PO generation if enabled."""
        try:
            db = SessionLocal()
            from app.db.models import AppSettings
            setting = db.query(AppSettings).filter(AppSettings.setting_key == "po_agent_enabled").first()
            if not setting or not setting.setting_value:
                logger.info("PO generation agent disabled, skipping")
                db.close()
                return
            db.close()

            from app.services.po_agent_service import po_agent_service
            db = SessionLocal()
            stats = po_agent_service.run_po_generation(db)
            db.commit()
            logger.info(f"PO generation complete: {stats}")
        except Exception as e:
            logger.error(f"PO generation job failed: {e}", exc_info=True)
        finally:
            try:
                db.close()
            except Exception:
                pass

    def _auto_po_job(self):
        """Draft POs in BC for new preferred-vendor demand (Draft status, no
        vendor email). Default OFF — runs only when AppSettings
        'auto_po_enabled' is explicitly true, since it writes to BC."""
        db = None
        try:
            db = SessionLocal()
            from app.db.models import AppSettings
            setting = db.query(AppSettings).filter(
                AppSettings.setting_key == "auto_po_enabled"
            ).first()
            if setting is None or not setting.setting_value:
                logger.info("Auto-PO disabled (AppSettings 'auto_po_enabled' not true), skipping")
                return

            from app.services.vendor_map_service import vendor_map_service
            from app.services.auto_po_service import auto_po_service
            vendor_map_service.refresh(db)
            db.commit()
            result = auto_po_service.run(db)
            db.commit()
            logger.info(
                f"Auto-PO complete: {result['drafted_po_count']} PO(s), "
                f"~${result['drafted_est_cost']:,.0f}, skipped {result['skipped_counts']}"
            )
        except Exception as e:
            logger.error(f"Auto-PO job failed: {e}", exc_info=True)
            if db is not None:
                db.rollback()
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _purchasing_report_job(self):
        """Refresh vendor mapping and email the daily purchasing digest.
        Default ON — only skipped if 'purchasing_report_enabled' is explicitly false."""
        db = None
        try:
            db = SessionLocal()
            from app.db.models import AppSettings
            setting = db.query(AppSettings).filter(
                AppSettings.setting_key == "purchasing_report_enabled"
            ).first()
            if setting is not None and not setting.setting_value:
                logger.info("Purchasing report disabled, skipping")
                return

            from app.services.vendor_map_service import vendor_map_service
            from app.services.purchasing_report_service import purchasing_report_service
            vendor_map_service.refresh(db)
            db.commit()
            result = purchasing_report_service.send_daily_report(db)
            logger.info(f"Purchasing report complete: {result}")
        except Exception as e:
            logger.error(f"Purchasing report job failed: {e}", exc_info=True)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _planning_workbook_job(self):
        """Build + deliver the daily planning workbook and store the weekly snapshot.
        Default ON — only skipped if 'planning_workbook_enabled' is explicitly false."""
        db = None
        try:
            db = SessionLocal()
            from app.db.models import AppSettings
            setting = db.query(AppSettings).filter(
                AppSettings.setting_key == "planning_workbook_enabled"
            ).first()
            if setting is not None and not setting.setting_value:
                logger.info("Planning workbook disabled, skipping")
                return

            from app.services.vendor_map_service import vendor_map_service
            from app.services.planning_workbook_service import planning_workbook_service
            vendor_map_service.refresh(db)
            db.commit()
            result = planning_workbook_service.build_and_deliver(db)
            logger.info(f"Planning workbook complete: {result}")
        except Exception as e:
            logger.error(f"Planning workbook job failed: {e}", exc_info=True)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _production_schedule_job(self):
        """Refresh the SharePoint production schedule from open BC sales orders,
        preserving hand-edited status and Pull from stock (see
        production_schedule_service). No-op if PRODSCHED_SHAREPOINT_ENABLED/DRIVE_ID
        aren't configured. Does not download Upwardor's open-order export."""
        try:
            from app.config import settings
            if not (settings.PRODSCHED_SHAREPOINT_ENABLED and settings.PRODSCHED_SHAREPOINT_DRIVE_ID):
                logger.info("Production schedule SharePoint publish not configured, skipping")
                return
            from app.services.production_schedule_service import production_schedule_service
            result = production_schedule_service.build_and_deliver()
            logger.info(f"Production schedule refresh complete: {result}")
        except Exception as e:
            logger.error(f"Production schedule job failed: {e}", exc_info=True)

    def _ops_tracker_job(self):
        """Refresh the order tracker and draft reminder emails. Does not send.

        A failed Business Central pull is logged and leaves the stored rows
        alone. Queued customer updates and supplier reminders stay pending
        until someone approves them in the portal.
        """
        db = None
        try:
            db = SessionLocal()
            from app.integrations.bc.client import bc_client
            from app.integrations.email.client import graph_client
            from app.services.ops_tracker_service import Actor, run_sync

            run_sync(
                db,
                bc_client,
                graph_client,
                actor=Actor(email="order-tracker", source="sync"),
            )
            db.commit()
            logger.info("Order tracker refresh drafted reminders without sending")
        except Exception as e:
            logger.error(f"Order tracker refresh failed: {e}", exc_info=True)
            if db is not None:
                try:
                    db.rollback()
                except Exception:
                    pass
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _weekly_late_updates_job(self):
        """Draft one late-order email per customer. Does not send, and does not write to BC.

        Reads open sales orders and purchase orders, plus the order tracker
        (supplier confirmations, expected dates, linked POs). Drafts wait on
        the order-tracker approval queue until someone approves one.
        """
        db = None
        try:
            db = SessionLocal()
            from app.integrations.bc.client import bc_client
            from app.services.weekly_late_updates import run_weekly_late_updates

            result = run_weekly_late_updates(db, bc=bc_client)
            db.commit()
            logger.info("Weekly late-order drafts queued without sending: %s", result)
        except Exception as e:
            logger.error(f"Weekly late-order drafts failed: {e}", exc_info=True)
            if db is not None:
                try:
                    db.rollback()
                except Exception:
                    pass
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _invoice_intake_job(self):
        """Poll the monitored mailbox for new vendor invoice attachments and
        run each through AI extraction + matching + BC Draft invoice creation
        (see invoice_intake_service). No-op if INVOICE_INTAKE_ENABLED is off."""
        db = None
        try:
            from app.config import settings
            if not settings.INVOICE_INTAKE_ENABLED:
                logger.info("Invoice intake disabled, skipping")
                return
            db = SessionLocal()
            from app.services.invoice_intake_service import invoice_intake_service
            result = invoice_intake_service.process_new_invoices(db)
            logger.info(f"Invoice intake complete: {result}")
        except Exception as e:
            logger.error(f"Invoice intake job failed: {e}", exc_info=True)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _supplier_confirmation_job(self):
        """Poll for supplier confirmations. Runs unless the intake flag is set false.

        Does not send email. Business Central expected-receipt writes follow
        SUPPLIER_CONFIRM_BC_WRITE, which stays off unless Joey turns it on.
        """
        db = None
        try:
            from app.config import settings
            if not settings.SUPPLIER_CONFIRM_INTAKE_ENABLED:
                logger.info("Supplier confirmation intake disabled, skipping")
                return
            db = SessionLocal()
            from app.services.supplier_confirmation_service import process_inbox
            result = process_inbox(db, write_bc=settings.SUPPLIER_CONFIRM_BC_WRITE)
            logger.info("Supplier confirmation intake complete: %s", result)
        except Exception as e:
            logger.error(f"Supplier confirmation job failed: {e}", exc_info=True)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _packing_slip_job(self):
        """Queue packing-slip drafts for new posted shipments.

        Off unless PACKING_SLIP_ENABLED. Emails the customer only when
        PACKING_SLIP_AUTO_SEND is on.
        """
        db = None
        try:
            from app.config import settings
            if not settings.PACKING_SLIP_ENABLED:
                logger.info("Packing slips disabled, skipping")
                return
            db = SessionLocal()
            from app.services.packing_slip_service import process_recent
            result = process_recent(db, auto_send=settings.PACKING_SLIP_AUTO_SEND)
            logger.info("Packing slip job complete: %s", result)
        except Exception as e:
            logger.error(f"Packing slip job failed: {e}", exc_info=True)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _vendor_ack_intake_job(self):
        """Poll joey@ and Finance@ for Upwardor order acknowledgements.

        No-op when VENDOR_ACK_INTAKE_ENABLED is off. Dry-run
        (VENDOR_ACK_DRY_RUN) stores rows and skips the BC Vendor Order No.
        write. See vendor_ack_intake_service.
        """
        db = None
        try:
            from app.config import settings
            if not settings.VENDOR_ACK_INTAKE_ENABLED:
                logger.info("Vendor ack intake disabled, skipping")
                return
            db = SessionLocal()
            from app.services.vendor_ack_intake_service import vendor_ack_intake_service
            result = vendor_ack_intake_service.process_new_acks(db)
            logger.info(f"Vendor ack intake complete: {result}")
        except Exception as e:
            logger.error(f"Vendor ack intake job failed: {e}", exc_info=True)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _order_board_sync_job(self):
        """Refresh the stored order board. Does not write to Business Central."""
        db = None
        try:
            db = SessionLocal()
            from app.integrations.bc.client import bc_client
            from app.integrations.email.client import graph_client
            from app.services.order_board_sync import run_sync
            result = run_sync(db, bc_client, graph_client)
            logger.info("Order board sync: %s", result.get("status"))
        except Exception as exc:
            logger.error("Order board sync failed: %s", exc, exc_info=True)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _order_board_ack_reminder_job(self):
        """Email vendors whose acknowledgement is late, or log the dry run."""
        db = None
        try:
            db = SessionLocal()
            from app.services.order_board_ack import run_ack_reminders
            result = run_ack_reminders(db)
            logger.info(
                "Order board ack reminders: sent=%s dry_run=%s",
                result.get("sent"),
                result.get("dry_run"),
            )
        except Exception as exc:
            logger.error("Order board ack reminders failed: %s", exc, exc_info=True)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _shop_tv_incoming_mail_job(self):
        """Poll the same mailboxes as vendor-ack intake. Off does not read mail."""
        db = None
        try:
            db = SessionLocal()
            from app.services.shop_tv_incoming import poll_shipping_mail
            result = poll_shipping_mail(db)
            logger.info("Shop TV incoming mail: %s", result)
        except Exception as exc:
            logger.error("Shop TV incoming mail failed: %s", exc, exc_info=True)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _email_send_queue_job(self):
        """Send any portal-scheduled weekly-email campaigns whose time has come.

        The /api/email-agent/schedule endpoint builds the campaign as a Mailchimp
        draft and records it locally with status='scheduled' and scheduled_at (naive
        UTC). This poll finds rows that are due and fires the free campaigns.send,
        then flips the row to 'sent'. Each campaign is handled independently so one
        failure (e.g. a deleted draft) doesn't block the rest.
        """
        from datetime import datetime as _dt
        from app.db.models import EmailCampaign
        from app.config import settings

        db = None
        try:
            db = SessionLocal()
            now = _dt.utcnow()
            due = (
                db.query(EmailCampaign)
                .filter(
                    EmailCampaign.status == "scheduled",
                    EmailCampaign.scheduled_at != None,  # noqa: E711
                    EmailCampaign.scheduled_at <= now,
                )
                .all()
            )
            if not due:
                return

            mc_api_key = settings.MAILCHIMP_API_KEY
            mc_server = settings.MAILCHIMP_SERVER_PREFIX
            if not all([mc_api_key, mc_server]):
                logger.warning("Email send queue: %d due but Mailchimp not configured", len(due))
                return

            import mailchimp_marketing as MailchimpMarketing
            from mailchimp_marketing.api_client import ApiClientError

            client = MailchimpMarketing.Client()
            client.set_config({"api_key": mc_api_key, "server": mc_server})

            sent = 0
            for campaign in due:
                cid = campaign.mailchimp_campaign_id
                if not cid:
                    logger.error("Email send queue: campaign %s has no Mailchimp id, skipping", campaign.id)
                    campaign.status = "error"
                    continue
                try:
                    client.campaigns.send(cid)
                    campaign.status = "sent"
                    campaign.sent_at = _dt.utcnow()
                    sent += 1
                    logger.info("Email send queue: sent campaign %s (mc=%s)", campaign.id, cid)
                except ApiClientError as e:
                    logger.error("Email send queue: Mailchimp send failed for %s: %s", cid, e.text)
                    campaign.status = "error"
                except Exception as e:
                    logger.error("Email send queue: send failed for %s: %s", cid, e, exc_info=True)
                    campaign.status = "error"
            db.commit()
            if sent:
                logger.info("Email send queue: %d/%d campaign(s) sent", sent, len(due))
        except Exception as e:
            logger.error(f"Email send queue job failed: {e}", exc_info=True)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _sales_order_sync_job(self):
        """Bulk-sync BC sales-order headers into the local SalesOrder table.
        Powers the Order Age Tracker dashboard."""
        from app.services.bc_sync_service import bc_sync_service
        db = None
        try:
            db = SessionLocal()
            stats = asyncio.run(bc_sync_service.sync_open_sales_orders_fast(db))
            logger.info(
                f"Sales order sync: {stats.get('orders_synced', 0)} new, "
                f"{stats.get('orders_updated', 0)} updated, "
                f"{len(stats.get('errors', []))} errors"
            )
            if stats.get("errors"):
                logger.warning(f"Sales order sync errors: {stats['errors'][:3]}")
        except Exception as e:
            logger.error(f"Sales order sync job failed: {e}", exc_info=True)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _schedule_kpi_catchup(self):
        """If this month has never been stored, calculate it once after startup.

        The page still does not wait on Business Central. The job runs in the
        scheduler thread.
        """
        try:
            from datetime import timedelta
            from app.services.kpi_snapshot_service import current_snapshot_ready
            if current_snapshot_ready():
                return
            self.scheduler.add_job(
                func=self._kpi_snapshot_job,
                trigger="date",
                run_date=datetime.now() + timedelta(seconds=30),
                id="kpi_snapshot_catchup",
                name="KPI snapshot catch-up when none is stored",
                replace_existing=True,
            )
            logger.info("KPI snapshot missing — catch-up scheduled")
        except Exception:
            logger.exception("Could not check for a stored KPI snapshot")

    def _kpi_snapshot_job(self):
        """Freeze last month if needed, then refresh the open month."""
        db = None
        try:
            from app.services.kpi_snapshot_service import run_nightly
            db = SessionLocal()
            done = run_nightly(db)
            logger.info("KPI snapshot job stored %s", ", ".join(done) or "nothing new")
        except Exception as e:
            logger.error(f"KPI snapshot job failed: {e}", exc_info=True)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _customer_quote_history_job(self):
        """Mirror recent Business Central sales quotes for the customer portal."""
        db = None
        try:
            from app.services.customer_quote_history import sync_customer_quote_history
            db = SessionLocal()
            summary = sync_customer_quote_history(db)
            logger.info(
                "Customer quote history sync: %s upserted, %s linked",
                summary.get("upserted", 0),
                summary.get("linked", 0),
            )
        except Exception as e:
            logger.error(f"Customer quote history sync failed: {e}", exc_info=True)
        finally:
            if db is not None:
                try:
                    db.close()
                except Exception:
                    pass

    def _get_next_run_time(self, job_id: str) -> str:
        """Get next scheduled run time for a job"""
        job = self.scheduler.get_job(job_id)
        if job and job.next_run_time:
            return job.next_run_time.strftime('%Y-%m-%d %H:%M:%S')
        return "Unknown"

    def get_status(self) -> dict:
        """
        Get scheduler status

        Returns:
            Dictionary with scheduler status
        """
        jobs_status = []

        for job in self.scheduler.get_jobs():
            jobs_status.append({
                'id': job.id,
                'name': job.name,
                'next_run': job.next_run_time.strftime('%Y-%m-%d %H:%M:%S') if job.next_run_time else None,
                'trigger': str(job.trigger)
            })

        return {
            'running': self.is_running,
            'jobs': jobs_status
        }


# Global singleton instance
_scheduler: SchedulerService = None


def get_scheduler() -> SchedulerService:
    """
    Get or create the global scheduler instance

    Returns:
        SchedulerService instance
    """
    global _scheduler

    if _scheduler is None:
        _scheduler = SchedulerService()

    return _scheduler
