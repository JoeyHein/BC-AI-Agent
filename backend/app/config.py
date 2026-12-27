"""
Configuration management using pydantic-settings
"""

from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional


class Settings(BaseSettings):
    """Application settings loaded from environment variables"""

    # Application
    APP_NAME: str = "BC AI Agent"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True
    SECRET_KEY: str = "change-me-in-production"

    # Business Central API
    BC_TENANT_ID: Optional[str] = None
    BC_CLIENT_ID: Optional[str] = None
    BC_CLIENT_SECRET: Optional[str] = None
    BC_ENVIRONMENT: str = "Sandbox"
    BC_COMPANY_ID: Optional[str] = None
    BC_COMPANY_NAME: str = "Open Distribution Company Inc."  # For OData endpoints
    BC_BASE_URL: str = "https://api.businesscentral.dynamics.com/v2.0"

    # Microsoft Graph API
    GRAPH_TENANT_ID: Optional[str] = None
    GRAPH_CLIENT_ID: Optional[str] = None
    GRAPH_CLIENT_SECRET: Optional[str] = None
    # Email inboxes (legacy - supports up to 10 inboxes)
    EMAIL_INBOX_1: Optional[str] = None
    EMAIL_INBOX_2: Optional[str] = None
    EMAIL_INBOX_3: Optional[str] = None
    EMAIL_INBOX_4: Optional[str] = None
    EMAIL_INBOX_5: Optional[str] = None
    EMAIL_INBOX_6: Optional[str] = None
    EMAIL_INBOX_7: Optional[str] = None
    EMAIL_INBOX_8: Optional[str] = None
    EMAIL_INBOX_9: Optional[str] = None
    EMAIL_INBOX_10: Optional[str] = None

    # Anthropic Claude AI
    ANTHROPIC_API_KEY: Optional[str] = None
    # Sonnet used by the BC assistant, the email agent, and other Sonnet calls.
    # The May 2025 Sonnet 4 snapshot was retired on 2026-06-15 and returns
    # 404 not_found_error. This default is Anthropic's recommended replacement.
    # Set ANTHROPIC_MODEL to move every Sonnet call without a code change.
    ANTHROPIC_MODEL: str = "claude-sonnet-5-5"

    # Google Maps — Distance Matrix API for install travel auto-lookup.
    # Resolves any town name to road-km from Medicine Hat. Optional; if
    # unset, install_pricing_service falls back to its static dict.
    GOOGLE_MAPS_API_KEY: Optional[str] = None

    # Database
    DATABASE_URL: str = "postgresql://user:password@localhost:5432/bc_ai_agent"
    DATABASE_ECHO: bool = False

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"

    # Azure Services
    AZURE_KEY_VAULT_URL: Optional[str] = None
    AZURE_STORAGE_CONNECTION_STRING: Optional[str] = None
    AZURE_APPLICATION_INSIGHTS_CONNECTION_STRING: Optional[str] = None

    # OpenPhone (Phase 1+)
    OPENPHONE_API_KEY: Optional[str] = None

    # CORS — comma-separated list of allowed origins
    ALLOWED_ORIGINS: str = "http://localhost:3000,http://localhost:3001,http://localhost:3002,http://localhost:3003,http://localhost:5173"

    # Application URLs
    API_URL: str = "http://localhost:8000"

    # Customer Portal Notifications
    NOTIFICATION_SENDER_EMAIL: str = "noreply@opendc.ca"
    ADMIN_NOTIFICATION_EMAILS: str = "joey@opendc.ca"  # Comma-separated list
    CUSTOMER_PORTAL_URL: str = "http://localhost:3000/portal"

    def customer_portal_href(self, path: str) -> str:
        """Build a BrowserRouter customer-portal URL, accepting legacy /customer.html bases."""
        base = (self.CUSTOMER_PORTAL_URL or "").rstrip("/")
        if base.endswith("/customer.html"):
            base = base[: -len("/customer.html")] + "/portal"
        elif not base.endswith("/portal"):
            base = f"{base}/portal"
        if not path.startswith("/"):
            path = f"/{path}"
        return f"{base}{path}"
    ADMIN_PORTAL_URL: str = "http://localhost:3001"

    # Daily planning workbook (4 AM job)
    # Recipients for the emailed workbook; falls back to ADMIN_NOTIFICATION_EMAILS.
    PLANNING_WORKBOOK_RECIPIENTS: Optional[str] = None  # comma-separated
    # SharePoint/Excel Online publish (fast-follow — needs Files/Sites Graph perm).
    # While disabled, delivery is by email attachment only.
    PLANNING_SHAREPOINT_ENABLED: bool = False
    PLANNING_SHAREPOINT_DRIVE_ID: Optional[str] = None       # Graph drive id of the doc library
    PLANNING_SHAREPOINT_FILE_PATH: str = "Planning/OPENDC_Planning.xlsx"  # path within the drive
    PLANNING_SHAREPOINT_WEB_URL: Optional[str] = None        # shown in the notification email

    # Production schedule (nightly job) — same Graph app/drive as the planning
    # workbook, different file. Shop-floor tracking sheet (Panels/Hardware/
    # Tracks/Springs/Shafts/Weather Stripping/Operators per open SO), hand-edited
    # directly in SharePoint/Excel Online between refreshes.
    PRODSCHED_SHAREPOINT_ENABLED: bool = False
    PRODSCHED_SHAREPOINT_DRIVE_ID: Optional[str] = None
    PRODSCHED_SHAREPOINT_FILE_PATH: str = "Production Schedule/OPENDC_Production_Schedule.xlsx"
    PRODSCHED_SHAREPOINT_WEB_URL: Optional[str] = None

    # AI invoice intake — reads vendor invoice PDFs from a monitored mailbox,
    # extracts + matches via Claude, and creates BC purchase invoices in
    # Draft status only (never posts). Defaults to the same inbox as the
    # existing email-quote monitor; point it at a dedicated invoices@ address
    # via env if that's where they actually land.
    INVOICE_INTAKE_ENABLED: bool = False
    INVOICE_INTAKE_MAILBOX: Optional[str] = None  # falls back to EMAIL_INBOX_1 if unset
    INVOICE_INTAKE_LOOKBACK_HOURS: int = 24

    # Upwardor (UPW) order-acknowledgement intake. Polls joey@ and Finance@
    # on an interval (not a Graph subscription), parses confirmation PDFs,
    # and writes Vendor Order No. onto the BC purchase order. Default OFF
    # so a deploy does not touch BC until the flag is flipped. Set
    # VENDOR_ACK_DRY_RUN=true to store rows and skip the BC PATCH.
    VENDOR_ACK_INTAKE_ENABLED: bool = False
    VENDOR_ACK_INTAKE_MAILBOXES: str = "joey@opendc.ca,Finance@opendc.ca"
    VENDOR_ACK_INTAKE_LOOKBACK_HOURS: int = 72
    VENDOR_ACK_INTAKE_INTERVAL_MINUTES: int = 20
    VENDOR_ACK_VENDOR_NO: str = "UPW"
    VENDOR_ACK_BC_WRITEBACK: bool = True
    VENDOR_ACK_DRY_RUN: bool = False
    # Page 50 published as an OData web service. v2.0 purchaseOrders does
    # not expose Vendor Order No. (Purchase Header field 66).
    VENDOR_ACK_BC_ODATA_ENTITY: str = "PurchaseOrder"
    VENDOR_ACK_BC_ODATA_FIELD: str = "Vendor_Order_No"

    # Order board. BC calls are cached so the office TV does not hammer the API.
    # Work Description is not on api/v2.0 salesOrders; it is read from the
    # published sales-order OData page when that page exists.
    ORDER_BOARD_CACHE_SECONDS: int = 180
    ORDER_BOARD_SO_ODATA_ENTITY: str = "SalesOrder"
    # Business Central's SalesOrder page publishes WorkDescription.
    # Work_Description is the name that returns HTTP 400 on this tenant.
    ORDER_BOARD_WORK_DESCRIPTION_FIELD: str = "WorkDescription"
    # Acknowledgement reminders. Off logs the messages and does not send them.
    ACK_REMINDER_EMAILS_ENABLED: bool = False
    # Elevated Doors (separate platform). The service key is preferred.
    # It is minted on Elevated Doors and shown once. The cookie is a
    # Better Auth session used only when the key is empty.
    ELEVATED_DOORS_BASE_URL: Optional[str] = None
    ELEVATED_DOORS_COOKIE: Optional[str] = None
    ELEVATED_DOORS_SERVICE_KEY: Optional[str] = None

    # Shop days after a supplier's expected receipt before the sales order
    # can leave. Used only to decide whether that supplier date makes the
    # sales order late against the customer's requested date.
    PLANNING_INTERNAL_LEAD_DAYS: int = 3

    # Supplier confirmation and status mail (Upwardor, Nice, Ultra-Lite,
    # Cardinal, Guardian, Elton, plus Upwardor open-order lists). The
    # mailbox poll is on by default. It stores the confirmation number,
    # promised date, and status, and queues Business Central changes.
    # Nothing is written to Business Central until someone approves that
    # one change. SUPPLIER_CONFIRM_BC_WRITE no longer patches on its own.
    # Set SUPPLIER_CONFIRM_INTAKE_ENABLED=false to stop the poll.
    # The manual run endpoint works either way. Neither flag sends email.
    SUPPLIER_CONFIRM_INTAKE_ENABLED: bool = True
    SUPPLIER_CONFIRM_BC_WRITE: bool = False
    SUPPLIER_CONFIRM_LOOKBACK_HOURS: int = 72

    # Packing slips for posted sales shipments. The job is off until
    # PACKING_SLIP_ENABLED. When it runs, slips are queued as drafts.
    # PACKING_SLIP_AUTO_SEND emails the customer; leave it off until Joey
    # turns it on. Approving one slip in the portal sends that slip only.
    PACKING_SLIP_ENABLED: bool = False
    PACKING_SLIP_AUTO_SEND: bool = False
    PACKING_SLIP_LOOKBACK_DAYS: int = 14
    # Full prefix for the OPENDC purchase-order release API, without
    # /companies(...). Leave empty to use api/opendc/purchasing/v1.0 under
    # BC_BASE_URL. The standard api/v2.0 purchaseOrders entity has no release
    # action. See docs/STAFF_PO_RELEASE.md.
    PO_RELEASE_BC_API_URL: Optional[str] = None
    # Same shape as PO_RELEASE_BC_API_URL, for page 70152 "OPENDC API PO
    # Receive". Leave empty to use the purchasing API prefix (v1.0). The
    # standard purchaseOrders action receiveAndInvoice also invoices.
    # See docs/STAFF_PO_RECEIVE.md.
    PO_RECEIVE_BC_API_URL: Optional[str] = None

    # Outlook review-draft To addresses, by BC vendor number, used instead of
    # the vendor card email. Format: VENDOR=addr1|addr2;VENDOR2=addr
    # UPW's card is AR@Upwardor.com; purchasing drafts go to the two buyers.
    # Set empty to fall back to the BC vendor email for every vendor.
    PO_REVIEW_DRAFT_RECIPIENTS: str = "UPW=mpadda@upwardor.com|mviljoen@upwardor.com"

    # Nightly auto-PO — drafts POs straight into BC (Draft, never emailed) for
    # new preferred-vendor demand. The runtime on/off switch is the AppSettings
    # key 'auto_po_enabled' (default OFF); this only tunes the demand horizon,
    # matching the purchasing engine's default.
    AUTO_PO_HORIZON_WEEKS: int = 5

    # Feature Flags
    ENABLE_EMAIL_MONITORING: bool = True
    ENABLE_AI_PARSING: bool = True
    ENABLE_VENDOR_INTELLIGENCE: bool = True
    ENABLE_CUSTOMER_NOTIFICATIONS: bool = True

    # Email Monitoring Settings
    EMAIL_CHECK_INTERVAL_MINUTES: int = 15  # How often to check for new emails

    # Mailchimp (Weekly Email Agent)
    MAILCHIMP_API_KEY: Optional[str] = None
    MAILCHIMP_SERVER_PREFIX: Optional[str] = None  # e.g. us14
    MAILCHIMP_AUDIENCE_ID: Optional[str] = None
    MAILCHIMP_FROM_NAME: str = "Joey at OPENDC"
    MAILCHIMP_FROM_EMAIL: str = "joey@opendc.ca"

    # Integrations (service-to-service API key for Donna PA and other AI agents)
    INTEGRATIONS_API_KEY: Optional[str] = None

    # Logging
    LOG_LEVEL: str = "INFO"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore"
    )

    @property
    def bc_api_url(self) -> str:
        """Construct full BC API URL"""
        if not all([self.BC_TENANT_ID, self.BC_ENVIRONMENT]):
            return ""
        return f"{self.BC_BASE_URL}/{self.BC_TENANT_ID}/{self.BC_ENVIRONMENT}/api/v2.0"

    @property
    def bc_odata_url(self) -> str:
        """Construct BC OData URL for web services"""
        if not all([self.BC_TENANT_ID, self.BC_ENVIRONMENT]):
            return ""
        return f"{self.BC_BASE_URL}/{self.BC_TENANT_ID}/{self.BC_ENVIRONMENT}/ODataV4"

    @property
    def bc_picking_api_url(self) -> str:
        """Construct the BC custom API URL for the Upwardor picking extension.

        Custom API pages live under api/{publisher}/{group}/{version}, NOT under
        api/v2.0. Requires the picking API pages (70134-70140) to be deployed to
        the target environment - until then every call here returns 404.
        """
        if not all([self.BC_TENANT_ID, self.BC_ENVIRONMENT]):
            return ""
        return (
            f"{self.BC_BASE_URL}/{self.BC_TENANT_ID}/{self.BC_ENVIRONMENT}"
            f"/api/upwardor/picking/v1.0"
        )

    @property
    def bc_purchasing_api_url(self) -> str:
        """Custom API that releases one purchase order.

        Lives under api/opendc/purchasing/v1.0, not api/v2.0. The page is
        bc-extension/purchase-order-release. Empty until BC_TENANT_ID and
        BC_ENVIRONMENT are set.
        """
        if not all([self.BC_TENANT_ID, self.BC_ENVIRONMENT]):
            return ""
        return (
            f"{self.BC_BASE_URL}/{self.BC_TENANT_ID}/{self.BC_ENVIRONMENT}"
            f"/api/opendc/purchasing/v1.0"
        )

    @property
    def is_production(self) -> bool:
        """Check if running in production"""
        return self.ENVIRONMENT.lower() == "production"


# Global settings instance
settings = Settings()
