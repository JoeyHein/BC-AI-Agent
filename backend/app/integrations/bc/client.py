"""
Business Central API Client with OAuth 2.0 Authentication
"""

import logging
import time
from typing import Optional, Dict, List, Any
import msal
import requests
from datetime import datetime, timedelta, date
from requests.adapters import HTTPAdapter

from app.config import settings

# Connection-pool sizing for the shared BC Session. urllib3 defaults to 10;
# quote generation fans out hundreds of OData calls, so keep a larger pool
# and reuse TLS connections instead of handshaking per request.
_BC_POOL_CONNECTIONS = 16
_BC_POOL_MAXSIZE = 32

logger = logging.getLogger(__name__)

# BC's OData write endpoints occasionally throw a transient "JIT load" /
# optimistic-concurrency error when a document (e.g. a sales quote) is
# written to twice in quick succession — the field values loaded when the
# request started have gone stale by the time BC computes derived fields
# (Amount, etc). It always fails BEFORE the record commits, so a retry is
# safe (never produces a duplicate line). Seen recurring on SQ-003035 and
# SQ-003118: a glazing line silently degraded to an unpriced Comment
# because the caller treated this as permanent and never retried.
_TRANSIENT_STATUS_CODES = {408, 409, 423, 429, 500, 502, 503, 504}
_TRANSIENT_MESSAGE_MARKERS = (
    "has changed in the database between initial and jit load",
    "the error may be transient",
)


def _prefer_order_row(rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Page 50 returns one row per document type. Vendor Order No. belongs
    on the Order row when Document_Type is present."""
    if not rows:
        return None
    for row in rows:
        doc_type = row.get("Document_Type")
        if doc_type is None:
            return row
        if str(doc_type).lower() in ("order", "1"):
            return row
    return rows[0]


# Bound action on bc-extension/purchase-order-release (page "OPENDC API PO Release").
# The standard api/v2.0 purchaseOrders page only publishes ReceiveAndInvoice.
PURCHASE_ORDER_RELEASE_ACTION = "Microsoft.NAV.Release"

# Bound actions on bc-extension/purchase-order-receive (page "OPENDC API PO Receive").
# ReceiveAndInvoice invoices the quantity it receives, so receipt posting does
# not go through api/v2.0 purchaseOrders.
PURCHASE_ORDER_RECEIVE_ENTITY = "purchaseOrderReceiptPosts"
PURCHASE_ORDER_RECEIVE_ACTION = "Microsoft.NAV.Receive"
PURCHASE_ORDER_RECEIPT_LOOKUP_ACTION = "Microsoft.NAV.FindReceipt"


class BCClientError(RuntimeError, requests.HTTPError):
    """A Business Central request failed. Callers must not treat this as an empty list."""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        response: Optional[requests.Response] = None,
    ):
        self.status_code = status_code if status_code is not None else getattr(response, "status_code", None)
        requests.HTTPError.__init__(self, message, response=response)


class BCUnavailableError(BCClientError):
    """BC is unreachable, throttling, or returning a transient server error."""


class BCNotFoundError(BCClientError):
    """The requested BC record does not exist."""


class BCValidationError(BCClientError):
    """BC rejected the request as invalid (dialog, 50005, 4xx validation)."""


def map_bc_http_error(
    response: requests.Response,
    *,
    url: str = "",
    message: Optional[str] = None,
) -> BCClientError:
    """Turn an HTTP error response into a typed BC exception."""
    status_code = response.status_code
    bc_message = message if message is not None else _bc_error_message(response)
    text = f"{status_code} {getattr(response, 'reason', '')} for url: {url} | BC: {bc_message}".strip()
    lowered = (bc_message or "").lower()
    if status_code == 404:
        return BCNotFoundError(text, status_code=status_code, response=response)
    if (
        status_code in (400, 422)
        or "dialogexception" in lowered
        or "50005" in (bc_message or "")
        or "dialogexception" in (response.text or "").lower()
    ):
        return BCValidationError(text, status_code=status_code, response=response)
    if status_code in _TRANSIENT_STATUS_CODES or status_code >= 500 or status_code in (401, 403):
        return BCUnavailableError(text, status_code=status_code, response=response)
    return BCClientError(text, status_code=status_code, response=response)


def build_bc_session() -> requests.Session:
    """Shared Session with a urllib3 pool so BC calls reuse TLS connections."""
    session = requests.Session()
    adapter = HTTPAdapter(
        pool_connections=_BC_POOL_CONNECTIONS,
        pool_maxsize=_BC_POOL_MAXSIZE,
        max_retries=0,
    )
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


class PurchaseOrderReleaseNotPublished(RuntimeError):
    """The OPENDC purchase-order release page is not callable in this company."""

    def __init__(self, message: str, *, status_code: Optional[int] = None):
        self.status_code = status_code
        super().__init__(message)


class PurchaseOrderReceiveNotPublished(RuntimeError):
    """The OPENDC purchase-order receive page is not callable in this company."""

    def __init__(self, message: str, *, status_code: Optional[int] = None):
        self.status_code = status_code
        super().__init__(message)


def _bc_error_message(response: requests.Response) -> str:
    try:
        body = response.json()
    except Exception:
        return (response.text or "")[:500]
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error.get("message"))[:500]
    return (response.text or "")[:500]


def _release_action_missing(message: str) -> bool:
    text = (message or "").lower()
    return (
        "was not found" in text
        or "methodnotfound" in text
        or "resource not found" in text
        or "no http resource was found" in text
    )


def _is_transient_bc_error(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if response is None:
        return False
    if response.status_code in _TRANSIENT_STATUS_CODES:
        return True
    body_text = (response.text or "").lower()
    return any(marker in body_text for marker in _TRANSIENT_MESSAGE_MARKERS)


class BusinessCentralClient:
    """Business Central API client with OAuth 2.0 authentication"""

    def __init__(self):
        self.tenant_id = settings.BC_TENANT_ID
        self.client_id = settings.BC_CLIENT_ID
        self.client_secret = settings.BC_CLIENT_SECRET
        self.base_url = settings.bc_api_url
        self.odata_url = settings.bc_odata_url
        self.picking_api_url = settings.bc_picking_api_url
        self.company_id = settings.BC_COMPANY_ID

        self._token: Optional[str] = None
        self._token_expires_at: Optional[datetime] = None
        self._session: Optional[requests.Session] = None

        # None = not yet probed, False = 404 (extension not deployed), True = OK
        self._picking_api_deployed: Optional[bool] = None

        # MSAL Confidential Client
        self.app: Optional[msal.ConfidentialClientApplication] = None

        if all([self.tenant_id, self.client_id, self.client_secret]):
            self._initialize_msal()
        else:
            logger.warning("BC credentials not configured. Client will not authenticate.")

    def _initialize_msal(self):
        """Initialize MSAL application. Tolerates invalid credentials (e.g. CI
        test env vars) by falling back to the unauthenticated state — real API
        calls will still fail, but module import succeeds. Catches broadly
        because MSAL's exception types vary across versions."""
        authority = f"https://login.microsoftonline.com/{self.tenant_id}"
        try:
            self.app = msal.ConfidentialClientApplication(
                self.client_id,
                authority=authority,
                client_credential=self.client_secret
            )
            logger.info("MSAL application initialized for BC authentication")
        except Exception as e:
            self.app = None
            logger.warning(f"MSAL init failed ({type(e).__name__}: {e}); BC client will not authenticate")

    def _get_access_token(self) -> str:
        """Get valid access token (with caching)"""
        # Check if we have a valid cached token
        if self._token and self._token_expires_at:
            if datetime.utcnow() < self._token_expires_at - timedelta(minutes=5):
                return self._token

        # Acquire new token
        if not self.app:
            raise ValueError("MSAL app not initialized. Check BC credentials.")

        scope = ["https://api.businesscentral.dynamics.com/.default"]

        result = self.app.acquire_token_for_client(scopes=scope)

        if "access_token" in result:
            self._token = result["access_token"]
            # Tokens typically expire in 1 hour
            self._token_expires_at = datetime.utcnow() + timedelta(seconds=result.get("expires_in", 3600))
            logger.info("Successfully acquired BC access token")
            return self._token
        else:
            error = result.get("error")
            error_description = result.get("error_description")
            logger.error(f"Failed to acquire BC token: {error} - {error_description}")
            raise Exception(f"Authentication failed: {error}")

    @property
    def _http(self) -> requests.Session:
        """Pooled Session. Created lazily so tests that construct via ``__new__`` still work."""
        session = getattr(self, "_session", None)
        if session is None:
            session = build_bc_session()
            self._session = session
        return session

    def _make_request(self, method: str, endpoint: str, max_retries: int = 2, **kwargs) -> Dict[str, Any]:
        """Make authenticated request to BC API.

        Retries transient BC errors (throttling, and the "JIT load" optimistic-
        concurrency error BC raises when a document is written to twice in
        quick succession) — see `_is_transient_bc_error`. These fail before
        the record commits, so retrying never creates a duplicate.
        """
        url = f"{self.base_url}/{endpoint}"
        base_headers = kwargs.pop("headers", {})
        backoff_seconds = 0.5

        for attempt in range(max_retries + 1):
            token = self._get_access_token()

            headers = dict(base_headers)
            headers["Authorization"] = f"Bearer {token}"
            headers["Content-Type"] = "application/json"

            logger.debug(f"{method.upper()} {url} (attempt {attempt + 1}/{max_retries + 1})")

            try:
                response = self._http.request(method, url, headers=headers, **kwargs)
            except requests.RequestException as exc:
                if attempt < max_retries:
                    logger.warning(
                        f"Transient BC transport error on {method.upper()} {url} "
                        f"(attempt {attempt + 1}/{max_retries + 1}), retrying in {backoff_seconds}s: {exc}"
                    )
                    time.sleep(backoff_seconds)
                    backoff_seconds *= 2
                    continue
                raise BCUnavailableError(f"Business Central is busy — retry ({exc})") from exc

            if response.status_code >= 400:
                logger.error(f"BC API error {response.status_code}: {response.text}")
                # Extract BC error message from response body so callers see the real reason
                bc_message = ""
                try:
                    error_body = response.json()
                    bc_message = error_body.get("error", {}).get("message", "")
                except Exception:
                    bc_message = response.text[:500] if response.text else ""
                error = map_bc_http_error(response, url=url, message=bc_message)
                if attempt < max_retries and _is_transient_bc_error(error):
                    logger.warning(
                        f"Transient BC error on {method.upper()} {url} "
                        f"(attempt {attempt + 1}/{max_retries + 1}), retrying in {backoff_seconds}s: {bc_message}"
                    )
                    time.sleep(backoff_seconds)
                    backoff_seconds *= 2
                    continue
                raise error

            return response.json() if response.content else {}

    def _fetch_raw_url(self, url: str) -> bytes:
        """Fetch raw bytes from a full URL (e.g. mediaReadLink). Used for PDF content streams."""
        token = self._get_access_token()

        headers = {"Authorization": f"Bearer {token}"}

        logger.debug(f"GET {url} (raw)")

        response = self._http.get(url, headers=headers)

        if response.status_code >= 400:
            logger.error(f"BC API error {response.status_code}: {response.text}")
            raise map_bc_http_error(response, url=url)

        return response.content

    # ==================== Companies ====================

    def get_companies(self) -> List[Dict[str, Any]]:
        """Get list of companies"""
        result = self._make_request("GET", "companies")
        return result.get("value", [])

    def get_company(self, company_id: Optional[str] = None) -> Dict[str, Any]:
        """Get specific company details"""
        cid = company_id or self.company_id
        if not cid:
            raise ValueError("Company ID not provided")

        result = self._make_request("GET", f"companies({cid})")
        return result

    # ==================== Customers ====================

    def get_customers(self, company_id: Optional[str] = None, top: int = 1000) -> List[Dict[str, Any]]:
        """Get list of customers, paginated through all results."""
        cid = company_id or self.company_id
        all_customers: List[Dict[str, Any]] = []
        url = f"{self.base_url}/companies({cid})/customers?$top={top}"

        while url:
            token = self._get_access_token()
            resp = self._http.get(url, headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            })
            if resp.status_code >= 400:
                logger.error(f"BC API error {resp.status_code}: {resp.text[:300]}")
                if strict:
                    raise RuntimeError(f"BC customers fetch failed ({resp.status_code}) after {len(all_customers)} rows")
                break
            data = resp.json()
            all_customers.extend(data.get("value", []))
            url = data.get("@odata.nextLink")

        return all_customers

    def get_customer(self, customer_id: str, company_id: Optional[str] = None) -> Dict[str, Any]:
        """Get specific customer"""
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/customers({customer_id})")
        return result

    def search_customers(self, search_term: str, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Search customers by name or number"""
        cid = company_id or self.company_id
        # Escape single quotes for OData filter
        safe_term = search_term.replace("'", "''")
        filter_query = f"contains(displayName,'{safe_term}')"
        result = self._make_request(
            "GET",
            f"companies({cid})/customers?$filter={filter_query}"
        )
        return result.get("value", [])

    def get_customer_by_number(self, customer_number: str,
                                company_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """One customer by BC customer number (for example ``ABES``)."""
        if not customer_number:
            return None
        cid = company_id or self.company_id
        safe = customer_number.replace("'", "''")
        result = self._make_request(
            "GET",
            f"companies({cid})/customers?$filter=number eq '{safe}'",
        )
        rows = result.get("value", [])
        return rows[0] if rows else None

    # ==================== Customers with Price Multiplier ====================

    def get_customers_with_multiplier(self, company_id: Optional[str] = None,
                                       top: int = 1000, strict: bool = False) -> List[Dict[str, Any]]:
        """
        Get all customers including priceMultiplierPercent field.
        Follows @odata.nextLink to paginate through all results.
        strict=True raises on a failed page instead of returning a partial list
        (callers that prune the local cache must never act on a partial read).
        """
        cid = company_id or self.company_id
        all_customers: List[Dict[str, Any]] = []
        url = f"{self.base_url}/companies({cid})/customers?$top={top}"

        while url:
            token = self._get_access_token()
            resp = self._http.get(url, headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            })
            if resp.status_code >= 400:
                logger.error(f"BC API error {resp.status_code}: {resp.text[:300]}")
                if strict:
                    raise RuntimeError(f"BC customers fetch failed ({resp.status_code}) after {len(all_customers)} rows")
                break
            data = resp.json()
            all_customers.extend(data.get("value", []))
            url = data.get("@odata.nextLink")

        logger.info(f"Fetched {len(all_customers)} customers from BC (paginated)")
        return all_customers

    def get_customer_with_multiplier(self, customer_id: str,
                                      company_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Get a single customer including priceMultiplierPercent field.
        """
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/customers({customer_id})")
        return result

    # ==================== Customer Price Group (OData V4) ====================
    # api/v2.0 customer endpoint does NOT expose customerPriceGroup.
    # Pull it from OData V4 CustomerList page (field: Customer_Price_Group).

    def get_all_customer_price_groups(self,
                                       company_id: Optional[str] = None) -> Dict[str, str]:
        """
        Bulk fetch every customer's Customer_Price_Group from OData V4 CustomerList.
        Returns {customer_no: group_code} for non-empty assignments.
        Used by bc_sync_service to enrich api/v2.0 customer payloads which
        omit the customerPriceGroup field.
        """
        company_segment = self._odata_v4_company_segment(company_id)
        url = (
            f"{self.odata_url}/{company_segment}/CustomerList"
            f"?$select=No,Customer_Price_Group&$top=500"
        )
        result: Dict[str, str] = {}
        try:
            token = self._get_access_token()
            while url:
                resp = self._http.get(
                    url,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                    timeout=30,
                )
                if resp.status_code >= 400:
                    logger.warning(f"get_all_customer_price_groups HTTP {resp.status_code}: {resp.text[:200]}")
                    break
                data = resp.json()
                for row in data.get("value", []):
                    no = row.get("No")
                    grp = row.get("Customer_Price_Group")
                    if no and grp:
                        result[no] = grp
                url = data.get("@odata.nextLink")
        except Exception as e:
            logger.warning(f"get_all_customer_price_groups failed: {e}")
        logger.info(f"Fetched {len(result)} customer→price-group assignments from OData V4")
        return result

    def get_customer_price_group(self, customer_no: str,
                                  company_id: Optional[str] = None) -> Optional[str]:
        """
        Live lookup of a customer's BC Customer_Price_Group code (e.g. 'GOLD').
        Returns the code string, or None if customer not found / no group assigned.
        Caller should NOT rely on the local BCCustomer.bc_price_group cache —
        it is populated from api/v2.0 which omits this field.
        """
        if not customer_no:
            return None
        company_segment = self._odata_v4_company_segment(company_id)
        safe_no = customer_no.replace("'", "''")
        url = (
            f"{self.odata_url}/{company_segment}/CustomerList"
            f"?$filter=No eq '{safe_no}'&$select=No,Customer_Price_Group&$top=1"
        )
        try:
            token = self._get_access_token()
            resp = self._http.get(
                url,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=30,
            )
            if resp.status_code >= 400:
                logger.warning(f"get_customer_price_group({customer_no}) HTTP {resp.status_code}: {resp.text[:200]}")
                return None
            rows = resp.json().get("value", [])
            if not rows:
                return None
            group = rows[0].get("Customer_Price_Group")
            return group or None
        except Exception as e:
            logger.warning(f"get_customer_price_group({customer_no}) failed: {e}")
            return None

    # ==================== Items ====================

    def get_items(self, company_id: Optional[str] = None, top: int = 100) -> List[Dict[str, Any]]:
        """Get list of items/products"""
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/items?$top={top}")
        return result.get("value", [])

    def get_all_items(self, company_id: Optional[str] = None,
                      page_size: int = 1000,
                      select: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Page through every item in BC. api/v2.0 items endpoint caps at 1000
        per page AND does NOT emit @odata.nextLink, so we drive $skip
        ourselves. Use `select` to trim payload (e.g. for cost-grid generation).
        """
        cid = company_id or self.company_id
        select_clause = f"&$select={select}" if select else ""
        all_items: List[Dict[str, Any]] = []
        skip = 0
        while True:
            url = (f"{self.base_url}/companies({cid})/items"
                   f"?$top={page_size}&$skip={skip}{select_clause}")
            token = self._get_access_token()
            resp = self._http.get(
                url,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=60,
            )
            if resp.status_code >= 400:
                logger.error(f"get_all_items HTTP {resp.status_code}: {resp.text[:300]}")
                break
            page = resp.json().get("value", [])
            all_items.extend(page)
            if len(page) < page_size:
                break
            skip += page_size
        logger.info(f"Fetched {len(all_items)} items from BC (paginated via $skip)")
        return all_items

    def get_item(self, item_id: str, company_id: Optional[str] = None) -> Dict[str, Any]:
        """Get specific item"""
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/items({item_id})")
        return result

    def search_items(self, search_term: str, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Search items by number (exact match)"""
        cid = company_id or self.company_id
        # BC doesn't support OR on distinct fields, so search by number first
        safe_term = search_term.replace("'", "''")
        filter_query = f"number eq '{safe_term}'"
        result = self._make_request(
            "GET",
            f"companies({cid})/items?$filter={filter_query}"
        )
        return result.get("value", [])

    def get_items_by_numbers(self, part_numbers: List[str],
                              company_id: Optional[str] = None,
                              errors: Optional[List[str]] = None) -> Dict[str, Dict[str, Any]]:
        """
        Batch-fetch items by part number from BC.

        Returns dict keyed by part number for O(1) lookup.
        Batches requests to stay under URL length limits (~40 items per call).
        """
        if not part_numbers:
            return {}

        cid = company_id or self.company_id
        # inventory/displayName/type/baseUnitOfMeasureCode are needed by the
        # purchasing demand engine (on-hand netting, description, service filter,
        # UoM); unitCost/unitPrice/postingGroup serve pricing. Additive — other
        # callers read a subset.
        select = ("$select=number,displayName,type,unitCost,unitPrice,inventory,"
                  "baseUnitOfMeasureCode,generalProductPostingGroupCode")
        result: Dict[str, Dict[str, Any]] = {}
        batch_size = 40

        for start in range(0, len(part_numbers), batch_size):
            batch = part_numbers[start:start + batch_size]
            filter_parts = " or ".join(
                f"number eq '{pn.replace(chr(39), chr(39)*2)}'" for pn in batch
            )
            endpoint = f"companies({cid})/items?$filter={filter_parts}&{select}"
            try:
                resp = self._make_request("GET", endpoint)
                for item in resp.get("value", []):
                    result[item["number"]] = item
            except Exception as e:
                logger.warning(f"Batch item fetch failed for {len(batch)} items: {e}")
                if errors is not None:
                    errors.append(str(e))

        return result

    def search_items_by_prefix(self, prefix: str, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Fetch all items whose number starts with a given prefix.
        Paginates with $top=1000 to collect all matches.
        """
        cid = company_id or self.company_id
        safe_prefix = prefix.replace("'", "''")
        filter_query = f"startswith(number,'{safe_prefix}')"
        select = "$select=number"
        all_items: List[Dict[str, Any]] = []
        skip = 0
        page_size = 1000

        while True:
            endpoint = (
                f"companies({cid})/items"
                f"?$filter={filter_query}&{select}&$top={page_size}&$skip={skip}"
            )
            result = self._make_request("GET", endpoint)
            items = result.get("value", [])
            all_items.extend(items)
            if len(items) < page_size:
                break
            skip += page_size

        logger.info(f"search_items_by_prefix('{prefix}'): found {len(all_items)} items")
        return all_items

    def search_items_for_read(self, search_term: str, top: int = 50,
                               company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Items matching a number or name, with price, cost, and on-hand qty.

        Exact number match is tried first. ``contains`` on number and display
        name fills out a search. A failed filter is skipped so one unsupported
        OData function does not hide the exact match.
        """
        cid = company_id or self.company_id
        safe = (search_term or "").replace("'", "''")
        if not safe:
            return []
        select = (
            "$select=number,displayName,type,unitCost,unitPrice,inventory,"
            "baseUnitOfMeasureCode,itemCategoryCode"
        )
        found: Dict[str, Dict[str, Any]] = {}
        for filt in (
            f"number eq '{safe}'",
            f"contains(number,'{safe}')",
            f"contains(displayName,'{safe}')",
        ):
            try:
                result = self._make_request(
                    "GET",
                    f"companies({cid})/items?$filter={filt}&{select}&$top={int(top)}",
                )
            except Exception as e:
                logger.warning(f"item search failed for {filt}: {e}")
                continue
            for item in result.get("value", []):
                number = item.get("number")
                if number and number not in found:
                    found[number] = item
            if len(found) >= top:
                break
        return list(found.values())[:top]

    def search_items_by_name(self, search_term: str, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Search items by display name (partial match)"""
        cid = company_id or self.company_id
        safe_term = search_term.replace("'", "''")
        filter_query = f"contains(displayName,'{safe_term}')"
        result = self._make_request(
            "GET",
            f"companies({cid})/items?$filter={filter_query}"
        )
        return result.get("value", [])

    # ==================== Posted Sales Invoices (OData V4) ====================

    def get_posted_sales_invoices(self, since_date: str,
                                   page_size: int = 500,
                                   company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Fetch posted sales invoices with their originating Order_No /
        Order_Date / Posting_Date / Shipment_Date so we can compute
        order-to-invoice cycle time.

        since_date: ISO 'YYYY-MM-DD'. Filters Posting_Date >= since.
        Paginates via @odata.nextLink.
        """
        company_segment = self._odata_v4_company_segment(company_id)
        select = (
            "$select=No,Order_No,Order_Date,Posting_Date,Document_Date,"
            "Shipment_Date,Quote_Date,Sell_to_Customer_Name,Bill_to_Customer_No,"
            "Amount_Including_VAT,External_Document_No"
        )
        url = (
            f"{self.odata_url}/{company_segment}/PostedSalesInvoices"
            f"?$filter=Posting_Date ge {since_date}&{select}&$top={page_size}"
        )
        rows: List[Dict[str, Any]] = []
        try:
            token = self._get_access_token()
            while url:
                resp = self._http.get(
                    url,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                    timeout=120,
                )
                if resp.status_code >= 400:
                    logger.error(f"get_posted_sales_invoices HTTP {resp.status_code}: {resp.text[:300]}")
                    break
                data = resp.json()
                rows.extend(data.get("value", []))
                url = data.get("@odata.nextLink")
        except Exception as e:
            logger.error(f"get_posted_sales_invoices failed: {e}")
        logger.info(f"Fetched {len(rows)} PostedSalesInvoices since {since_date}")
        return rows

    # ==================== Sales Prices (OData V4) ====================
    # BC's modern Sales Pricing experience exposes price-list lines via the
    # SalesPriceLists OData V4 page in this tenant. Field shape (verified
    # against Production tenant 2026-05-06):
    #   Price_List_Code, Line_No, Source_Type (str), Assign_to_No,
    #   Product_No, Description, Unit_Price, Unit_Cost, Line_Discount_Percent,
    #   Starting_Date, Ending_Date, Minimum_Quantity, Unit_of_Measure_Code.
    # Source_Type values use SPACES, not underscores ("All Customers").
    # 0001-01-01 is BC's sentinel for "no date set" (treat as always-active).
    SALES_PRICE_ENTITY = "SalesPriceLists"
    BC_NULL_DATE = "0001-01-01"

    def _odata_v4_company_segment(self, company_id: Optional[str] = None) -> str:
        """OData V4 uses Company('Display Name'), not the api/v2.0 GUID form."""
        cid = company_id or self.company_id
        # Caller can pass the display name; if a GUID was passed, we still need
        # the display name for OData V4. Resolve via api/v2.0 once.
        if cid and "-" in cid and len(cid) >= 32:
            company = self.get_company(cid)
            display = company.get("displayName") or company.get("name") or ""
        else:
            display = cid or ""
        # OData V4 wants single-quoted, URL-encoded display name
        from urllib.parse import quote
        safe = display.replace("'", "''")
        return f"Company('{quote(safe, safe='')}')"

    # Source_Type values used in SalesPriceLists (note: spaces, not underscores)
    _SOURCE_TYPE_LABEL = {
        0: "All Customers",
        1: "Customer",
        2: "Customer Price Group",
    }

    def get_sales_price_lines(
        self,
        item_no: str,
        source_type: int,
        source_no: str = "",
        qty: float = 1.0,
        as_of_date: Optional[str] = None,
        company_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Query BC SalesPriceLists for entries matching (item_no, source_type, source_no).

        source_type:
          0 = All Customers (source_no ignored)
          1 = Customer       (source_no = customer number, e.g. "C00100")
          2 = Customer Price Group (source_no = group code, e.g. "GOLD")

        as_of_date: ISO date string (YYYY-MM-DD); defaults to today.
        Returns dict with: available, entity, entries, error, queried_url.
        """
        if not as_of_date:
            as_of_date = datetime.utcnow().strftime("%Y-%m-%d")

        company_segment = self._odata_v4_company_segment(company_id)
        safe_item = item_no.replace("'", "''")
        safe_source = source_no.replace("'", "''")
        source_label = self._SOURCE_TYPE_LABEL.get(source_type, "All Customers")
        null_date = self.BC_NULL_DATE

        # SalesPriceLists field shape — see SALES_PRICE_ENTITY notes above.
        # Active-date window: a row is active when its Starting_Date is the
        # BC null sentinel OR <= today, AND Ending_Date is the sentinel OR >= today.
        filter_expr = (
            f"Product_No eq '{safe_item}' "
            f"and Source_Type eq '{source_label}'"
            + (f" and Assign_to_No eq '{safe_source}'" if source_type != 0 else "")
            + f" and Minimum_Quantity le {qty}"
            + f" and (Starting_Date eq {null_date} or Starting_Date le {as_of_date})"
            + f" and (Ending_Date eq {null_date} or Ending_Date ge {as_of_date})"
        )

        url = (
            f"{self.odata_url}/{company_segment}/{self.SALES_PRICE_ENTITY}"
            f"?$filter={filter_expr}"
        )
        try:
            token = self._get_access_token()
            resp = self._http.get(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                },
                timeout=30,
            )
            if resp.status_code == 404:
                return {
                    "available": False,
                    "entity": None,
                    "entries": [],
                    "error": f"{self.SALES_PRICE_ENTITY} not exposed in this BC tenant (404)",
                    "queried_url": url,
                }
            if resp.status_code >= 400:
                return {
                    "available": False,
                    "entity": self.SALES_PRICE_ENTITY,
                    "entries": [],
                    "error": f"HTTP {resp.status_code} — {resp.text[:300]}",
                    "queried_url": url,
                }
            data = resp.json()
            return {
                "available": True,
                "entity": self.SALES_PRICE_ENTITY,
                "entries": data.get("value", []),
                "error": None,
                "queried_url": url,
            }
        except Exception as e:
            return {
                "available": False,
                "entity": self.SALES_PRICE_ENTITY,
                "entries": [],
                "error": f"{type(e).__name__}: {e}",
                "queried_url": url,
            }

    # Purchase price lists. Same OData V4 shape as SalesPriceLists, for the
    # vendor side of BC's price-list experience. Purchase lines carry
    # Direct_Unit_Cost (the PO direct unit cost). Source_Type is "Vendor"
    # or "All Vendors" — spaces, matching the sales captions.
    PURCHASE_PRICE_ENTITY = "PurchasePriceLists"
    _PURCHASE_SOURCE_VENDOR = "Vendor"
    _PURCHASE_SOURCE_ALL_VENDORS = "All Vendors"

    def get_purchase_price_lines(
        self,
        item_no: str,
        vendor_no: str = "",
        unit_of_measure: str = "",
        qty: float = 1.0,
        as_of_date: Optional[str] = None,
        company_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Read vendor purchase-price lines for one item. Does not write.

        Filters the date-valid window the same way as get_sales_price_lines:
        Starting_Date is blank or on/before ``as_of_date``, and Ending_Date
        is blank or on/after that date. ``0001-01-01`` is BC's blank date.

        ``vendor_no`` limits the rows to that vendor (Source_Type Vendor,
        Assign_to_No). Blank vendor_no reads All Vendors. ``unit_of_measure``
        limits Unit_of_Measure_Code when set. ``qty`` keeps rows whose
        Minimum_Quantity is less than or equal to the PO quantity.

        Returns dict with: available, entity, entries, error, queried_url.
        """
        if not as_of_date:
            as_of_date = datetime.utcnow().strftime("%Y-%m-%d")

        company_segment = self._odata_v4_company_segment(company_id)
        safe_item = (item_no or "").replace("'", "''")
        safe_vendor = (vendor_no or "").replace("'", "''")
        safe_uom = (unit_of_measure or "").replace("'", "''")
        null_date = self.BC_NULL_DATE
        source_label = self._PURCHASE_SOURCE_VENDOR if safe_vendor else self._PURCHASE_SOURCE_ALL_VENDORS

        filter_expr = (
            f"Product_No eq '{safe_item}' "
            f"and Source_Type eq '{source_label}'"
            + (f" and Assign_to_No eq '{safe_vendor}'" if safe_vendor else "")
            + (f" and Unit_of_Measure_Code eq '{safe_uom}'" if safe_uom else "")
            + f" and Minimum_Quantity le {qty}"
            + f" and (Starting_Date eq {null_date} or Starting_Date le {as_of_date})"
            + f" and (Ending_Date eq {null_date} or Ending_Date ge {as_of_date})"
        )
        url = (
            f"{self.odata_url}/{company_segment}/{self.PURCHASE_PRICE_ENTITY}"
            f"?$filter={filter_expr}"
        )
        try:
            token = self._get_access_token()
            resp = self._http.get(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                },
                timeout=30,
            )
            if resp.status_code == 404:
                return {
                    "available": False,
                    "entity": None,
                    "entries": [],
                    "error": f"{self.PURCHASE_PRICE_ENTITY} not exposed in this BC tenant (404)",
                    "queried_url": url,
                }
            if resp.status_code >= 400:
                return {
                    "available": False,
                    "entity": self.PURCHASE_PRICE_ENTITY,
                    "entries": [],
                    "error": f"HTTP {resp.status_code} — {resp.text[:300]}",
                    "queried_url": url,
                }
            data = resp.json()
            return {
                "available": True,
                "entity": self.PURCHASE_PRICE_ENTITY,
                "entries": data.get("value", []),
                "error": None,
                "queried_url": url,
            }
        except Exception as e:
            return {
                "available": False,
                "entity": self.PURCHASE_PRICE_ENTITY,
                "entries": [],
                "error": f"{type(e).__name__}: {e}",
                "queried_url": url,
            }

    # ==================== Sales Quotes ====================

    def get_sales_quotes(self, company_id: Optional[str] = None, top: int = 100) -> List[Dict[str, Any]]:
        """Get list of sales quotes"""
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/salesQuotes?$top={top}")
        return result.get("value", [])

    def list_all_sales_quotes(
        self,
        company_id: Optional[str] = None,
        *,
        document_date_from: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Every sales quote, following ``@odata.nextLink``.

        ``document_date_from`` is an ISO date (YYYY-MM-DD). Failures raise
        ``BCClientError`` so a short page cannot look like a complete set.
        """
        cid = company_id or self.company_id
        url = f"{self.base_url}/companies({cid})/salesQuotes?$orderby=documentDate desc"
        if document_date_from:
            url += f"&$filter=documentDate ge {document_date_from}"
        try:
            return self._paginate_v2(url, "sales quotes", strict=True)
        except Exception as exc:
            raise BCClientError(f"Business Central quote list failed: {exc}") from exc

    def list_sales_quotes(self, search: Optional[str] = None, skip: int = 0,
                           top: int = 50, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Sales quotes, newest number first, optional number search, one page.

        ``number desc`` is newest-first: SQ numbers are zero-padded and assigned
        in order. ``search`` is a substring of the quote number.
        """
        cid = company_id or self.company_id
        parts = [
            "$orderby=number desc",
            f"$top={int(top)}",
            f"$skip={int(skip)}",
        ]
        term = (search or "").strip()
        if term:
            safe = term.replace("'", "''")
            parts.append(f"$filter=contains(number,'{safe}')")
        result = self._make_request(
            "GET",
            f"companies({cid})/salesQuotes?{'&'.join(parts)}",
        )
        return result.get("value", [])

    def get_sales_quote(self, quote_id: str, company_id: Optional[str] = None) -> Dict[str, Any]:
        """Get specific sales quote"""
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/salesQuotes({quote_id})")
        return result

    def get_sales_quote_by_number(self, quote_number: str, company_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Get sales quote by document number (e.g. 'SQ-003058')"""
        cid = company_id or self.company_id
        safe = quote_number.replace("'", "''")
        result = self._make_request(
            "GET",
            f"companies({cid})/salesQuotes?$filter=number eq '{safe}'"
        )
        quotes = result.get("value", [])
        return quotes[0] if quotes else None

    def create_sales_quote(self, quote_data: Dict[str, Any], company_id: Optional[str] = None) -> Dict[str, Any]:
        """Create new sales quote (draft)"""
        cid = company_id or self.company_id
        result = self._make_request(
            "POST",
            f"companies({cid})/salesQuotes",
            json=quote_data
        )
        logger.info(f"Created sales quote: {result.get('number', 'N/A')}")
        return result

    def update_sales_quote(self, quote_id: str, quote_data: Dict[str, Any], etag: str = "*", company_id: Optional[str] = None) -> Dict[str, Any]:
        """Update existing sales quote. Pass etag from GET response for optimistic concurrency."""
        cid = company_id or self.company_id
        result = self._make_request(
            "PATCH",
            f"companies({cid})/salesQuotes({quote_id})",
            json=quote_data,
            headers={"If-Match": etag},
        )
        return result

    def delete_sales_quote(self, quote_id: str, company_id: Optional[str] = None) -> bool:
        """Delete a sales quote"""
        cid = company_id or self.company_id
        self._make_request("DELETE", f"companies({cid})/salesQuotes({quote_id})")
        logger.info(f"Deleted sales quote: {quote_id}")
        return True

    # ==================== Sales Quote Lines ====================

    def get_quote_lines(self, quote_id: str, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get lines for a sales quote"""
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/salesQuotes({quote_id})/salesQuoteLines")
        return result.get("value", [])

    def get_document_lines(self, relative_path: str, company_id: Optional[str] = None,
                            page_size: int = 200) -> List[Dict[str, Any]]:
        """Every line on a document, including comment lines.

        Pages with ``$skip`` because a single GET stops at BC's page size.
        ``relative_path`` is the collection under the company, for example
        ``salesQuotes({id})/salesQuoteLines``.
        """
        cid = company_id or self.company_id
        relative_path = (relative_path or "").lstrip("/")
        out: List[Dict[str, Any]] = []
        skip = 0
        while True:
            result = self._make_request(
                "GET",
                f"companies({cid})/{relative_path}?$top={int(page_size)}&$skip={skip}",
            )
            page = result.get("value", [])
            out.extend(page)
            if len(page) < page_size:
                break
            skip += page_size
            if skip > 10000:
                logger.warning("Stopped paging %s at %s lines", relative_path, len(out))
                break
        return out

    def add_quote_line(self, quote_id: str, line_data: Dict[str, Any], company_id: Optional[str] = None) -> Dict[str, Any]:
        """Add line to sales quote"""
        cid = company_id or self.company_id
        # BC enforces a 100-character limit on line descriptions — truncate if needed
        if "description" in line_data and line_data["description"] and len(line_data["description"]) > 100:
            line_data = {**line_data, "description": line_data["description"][:97] + "..."}
        result = self._make_request(
            "POST",
            f"companies({cid})/salesQuotes({quote_id})/salesQuoteLines",
            json=line_data
        )
        return result

    def update_quote_line(self, quote_id: str, line_id: str, etag: str, update_data: Dict[str, Any], company_id: Optional[str] = None) -> Dict[str, Any]:
        """Update a sales quote line (PATCH). Uses If-Match to satisfy BC's optimistic concurrency."""
        cid = company_id or self.company_id
        result = self._make_request(
            "PATCH",
            f"companies({cid})/salesQuotes({quote_id})/salesQuoteLines({line_id})",
            json=update_data,
            headers={"If-Match": etag},
        )
        return result

    def delete_quote_line(self, quote_id: str, line_id: str, company_id: Optional[str] = None) -> bool:
        """Delete a sales quote line. BC accepts If-Match: * here (no ETag needed)."""
        cid = company_id or self.company_id
        self._make_request(
            "DELETE",
            f"companies({cid})/salesQuotes({quote_id})/salesQuoteLines({line_id})",
            headers={"If-Match": "*"},
        )
        return True

    def _set_line_output(self, entity: str, key: str, doc_number: str, line_no: int,
                          output: bool, max_retries: int = 2) -> None:
        """Shared GET-etag-then-PATCH implementation for the Output flag on a
        quote or order line via OData (the v2.0 API doesn't expose 'Output').
        Retries transient BC errors on both the GET and the PATCH — same
        errors _make_request retries, but these calls bypass it because they
        need raw etag handling. Unretried, a transient BC error here used to
        fail silently (just a warning log) and permanently drop the Output
        flag; see get_quote_output_map / set_order_line_output for the
        quote-to-order fallback path this was found to break."""
        url = f"{self.odata_url}/{entity}({key})"
        backoff_seconds = 0.5

        for attempt in range(max_retries + 1):
            token = self._get_access_token()
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
            get_resp = self._http.get(url, headers=headers, timeout=30)
            if get_resp.status_code >= 400:
                if attempt < max_retries and get_resp.status_code in _TRANSIENT_STATUS_CODES:
                    logger.warning(f"Transient error GETting {doc_number} line {line_no} for Output "
                                   f"(attempt {attempt + 1}/{max_retries + 1}): {get_resp.status_code}")
                    time.sleep(backoff_seconds)
                    backoff_seconds *= 2
                    continue
                logger.warning(f"Could not GET OData line for Output flag: {get_resp.status_code}")
                return
            etag = get_resp.json().get("@odata.etag", "*")

            patch_headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "If-Match": etag,
            }
            resp = self._http.patch(url, json={"Output": output}, headers=patch_headers, timeout=30)
            if resp.status_code < 300:
                logger.info(f"Set Output={output} on {doc_number} line {line_no}")
                return
            if attempt < max_retries and resp.status_code in _TRANSIENT_STATUS_CODES:
                logger.warning(f"Transient error PATCHing {doc_number} line {line_no} for Output "
                               f"(attempt {attempt + 1}/{max_retries + 1}): {resp.status_code}")
                time.sleep(backoff_seconds)
                backoff_seconds *= 2
                continue
            logger.warning(f"Failed to set Output on {doc_number} line {line_no}: {resp.status_code}")
            return

    def set_quote_line_output(self, quote_number: str, line_no: int, output: bool = True) -> None:
        """
        Set the Output flag on a sales quote line via OData.

        The standard v2.0 salesQuoteLines API doesn't expose the 'Output' field,
        so we use the Sales_QuoteSalesLines_Excel OData endpoint directly.
        When Output=True on a Comment line, BC shows it on printed quotes
        and subtotals the items below it.
        """
        key = f"Document_Type='Quote',Document_No='{quote_number}',Line_No={line_no}"
        self._set_line_output("Sales_QuoteSalesLines_Excel", key, quote_number, line_no, output)

    def set_order_line_output(self, order_number: str, line_no: int, output: bool = True) -> None:
        """
        Set the Output flag on a sales order line via OData — the order-side
        counterpart to set_quote_line_output. Needed because BC's native
        salesQuotes-to-salesOrders makeOrder action sometimes fails (e.g.
        "Requested delivery date must be populated" — the v2.0 quote entity
        never sets that field) and _manual_quote_to_order then rebuilds the
        order's lines from scratch, which does NOT carry the quote lines'
        Output flag along. Without this, every door-package header loses its
        subtotal grouping and the printed order comes out fully itemized.
        """
        key = f"Document_Type='Order',Document_No='{order_number}',Line_No={line_no}"
        self._set_line_output("Sales_Order_Line_Excel", key, order_number, line_no, output)

    def get_quote_output_map(self, quote_number: str, company_id: Optional[str] = None) -> Dict[int, bool]:
        """Bulk-fetch the Output flag for every line on a quote, keyed by
        Line_No. Used to carry Output flags across when a quote's lines are
        copied onto a manually-created order (see _manual_quote_to_order) —
        fetch this BEFORE the source quote is deleted."""
        safe_no = quote_number.replace("'", "''")
        url = (
            f"{self.odata_url}/Sales_QuoteSalesLines_Excel"
            f"?$filter=Document_No eq '{safe_no}'&$select=Line_No,Output"
        )
        try:
            token = self._get_access_token()
            resp = self._http.get(
                url,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=30,
            )
            if resp.status_code >= 400:
                logger.warning(f"get_quote_output_map({quote_number}) HTTP {resp.status_code}: {resp.text[:200]}")
                return {}
            return {row["Line_No"]: bool(row.get("Output")) for row in resp.json().get("value", [])}
        except Exception as e:
            logger.warning(f"get_quote_output_map({quote_number}) failed: {e}")
            return {}

    # ==================== Quote PDF (BC built-in) ====================

    def get_quote_pdf(self, quote_id: str, company_id: Optional[str] = None) -> bytes:
        """
        Download the PDF for a sales quote using BC's built-in PDF generation.

        BC v2.0 API two-step flow:
        1. GET .../pdfDocument → metadata with content@odata.mediaReadLink
        2. GET that mediaReadLink URL → binary PDF bytes

        Args:
            quote_id: The BC sales quote ID (GUID)
            company_id: Optional company ID

        Returns:
            PDF file content as bytes
        """
        cid = company_id or self.company_id
        endpoint = f"companies({cid})/salesQuotes({quote_id})/pdfDocument"

        # Step 1: get pdfDocument metadata (contains the mediaReadLink)
        result = self._make_request("GET", endpoint)

        doc = result.get("value", [result])[0] if result.get("value") else result
        content_url = (
            doc.get("content@odata.mediaReadLink")
            or doc.get("pdfDocumentContent@odata.mediaReadLink")
        )

        if not content_url:
            raise ValueError(f"No PDF mediaReadLink returned for quote {quote_id}")

        # Step 2: fetch binary PDF from the mediaReadLink
        logger.info(f"Fetching quote PDF from: {content_url}")
        pdf_bytes = self._fetch_raw_url(content_url)

        if not pdf_bytes:
            raise ValueError(f"Empty PDF content for quote {quote_id}")

        logger.info(f"Downloaded PDF for quote {quote_id} ({len(pdf_bytes)} bytes)")
        return pdf_bytes

    def download_quote_pdf_to_file(self, quote_id: str, output_path: str,
                                    company_id: Optional[str] = None) -> str:
        """
        Download quote PDF and save to a file.

        Args:
            quote_id: The BC sales quote ID (GUID)
            output_path: File path to save the PDF
            company_id: Optional company ID

        Returns:
            The output file path
        """
        pdf_bytes = self.get_quote_pdf(quote_id, company_id)

        with open(output_path, "wb") as f:
            f.write(pdf_bytes)

        logger.info(f"Saved quote PDF to {output_path}")
        return output_path

    # ==================== Order PDF (BC built-in) ====================

    def get_order_confirmation_pdf(self, order_id: str, company_id: Optional[str] = None) -> bytes:
        """
        Download the PDF for a sales order using BC's built-in PDF generation.

        Args:
            order_id: The BC sales order ID (GUID)
            company_id: Optional company ID

        Returns:
            PDF file content as bytes
        """
        cid = company_id or self.company_id
        endpoint = f"companies({cid})/salesOrders({order_id})/pdfDocument"

        # Step 1: get pdfDocument metadata (contains the mediaReadLink)
        result = self._make_request("GET", endpoint)

        doc = result.get("value", [result])[0] if result.get("value") else result
        content_url = (
            doc.get("content@odata.mediaReadLink")
            or doc.get("pdfDocumentContent@odata.mediaReadLink")
        )

        if not content_url:
            raise ValueError(f"No PDF mediaReadLink returned for order {order_id}")

        # Step 2: fetch binary PDF from the mediaReadLink
        logger.info(f"Fetching order PDF from: {content_url}")
        pdf_bytes = self._fetch_raw_url(content_url)

        if not pdf_bytes:
            raise ValueError(f"Empty PDF content for order {order_id}")

        logger.info(f"Downloaded PDF for order {order_id} ({len(pdf_bytes)} bytes)")
        return pdf_bytes

    def get_invoice_pdf(self, invoice_id: str, company_id: Optional[str] = None) -> bytes:
        """Download the PDF for a posted sales invoice."""
        cid = company_id or self.company_id
        endpoint = f"companies({cid})/salesInvoices({invoice_id})/pdfDocument"
        result = self._make_request("GET", endpoint)
        doc = result.get("value", [result])[0] if result.get("value") else result
        content_url = (
            doc.get("content@odata.mediaReadLink")
            or doc.get("pdfDocumentContent@odata.mediaReadLink")
        )
        if not content_url:
            raise ValueError(f"No PDF mediaReadLink returned for invoice {invoice_id}")
        pdf_bytes = self._fetch_raw_url(content_url)
        if not pdf_bytes:
            raise ValueError(f"Empty PDF content for invoice {invoice_id}")
        return pdf_bytes

    # ==================== Vendors ====================

    def get_vendors(self, company_id: Optional[str] = None, top: int = 100) -> List[Dict[str, Any]]:
        """Get list of vendors"""
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/vendors?$top={top}")
        return result.get("value", [])

    # ==================== Purchase Orders ====================

    def get_purchase_orders(self, company_id: Optional[str] = None, top: int = 100) -> List[Dict[str, Any]]:
        """Get list of purchase orders"""
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/purchaseOrders?$top={top}")
        return result.get("value", [])

    def create_purchase_order(self, po_data: Dict[str, Any], company_id: Optional[str] = None) -> Dict[str, Any]:
        """Create a new purchase order in BC"""
        cid = company_id or self.company_id
        result = self._make_request(
            "POST",
            f"companies({cid})/purchaseOrders",
            json=po_data
        )
        return result

    def update_purchase_order(self, po_id: str, po_data: Dict[str, Any],
                               company_id: Optional[str] = None) -> Dict[str, Any]:
        """PATCH a purchase-order header (api/v2.0).

        If-Match * — staff corrections target the current Draft header, and a
        stale etag should not block a date the purchaser just confirmed.
        ``po_data`` is the purchaseOrders field set, for example
        ``{"requestedReceiptDate": "2026-11-03"}``.
        """
        cid = company_id or self.company_id
        return self._make_request(
            "PATCH",
            f"companies({cid})/purchaseOrders({po_id})",
            json=po_data,
            headers={"If-Match": "*"},
        )

    def add_purchase_order_line(self, po_id: str, line_data: Dict[str, Any],
                                 company_id: Optional[str] = None) -> Dict[str, Any]:
        """Add a line item to a purchase order"""
        cid = company_id or self.company_id
        result = self._make_request(
            "POST",
            f"companies({cid})/purchaseOrders({po_id})/purchaseOrderLines",
            json=line_data
        )
        return result

    def update_purchase_order_line(self, po_id: str, line_id: str, line_data: Dict[str, Any],
                                    company_id: Optional[str] = None) -> Dict[str, Any]:
        """PATCH one purchase-order line. ``line_data`` is the api/v2.0 field set
        (quantity, description, directUnitCost, lineObjectNumber, …).

        If-Match * — staff edits target the current Draft line, and a stale
        etag should not block a correction the purchaser just confirmed.
        """
        cid = company_id or self.company_id
        return self._make_request(
            "PATCH",
            f"companies({cid})/purchaseOrders({po_id})/purchaseOrderLines({line_id})",
            json=line_data,
            headers={"If-Match": "*"},
        )

    def delete_purchase_order_line(self, po_id: str, line_id: str,
                                    company_id: Optional[str] = None) -> bool:
        """DELETE one purchase-order line. Draft lines only; callers check status."""
        cid = company_id or self.company_id
        self._make_request(
            "DELETE",
            f"companies({cid})/purchaseOrders({po_id})/purchaseOrderLines({line_id})",
            headers={"If-Match": "*"},
        )
        return True

    def get_open_purchase_orders_with_lines(self, company_id: Optional[str] = None,
                                             top: int = 100) -> List[Dict[str, Any]]:
        """All open purchase orders with their lines expanded. Used by the
        purchasing engine to net out quantity already on order.

        NOTE: we do NOT filter on the header `fullyReceived` flag — BC doesn't
        maintain it reliably (most unreceived POs come back with it true/null,
        so `fullyReceived eq false` returned only a handful of ~49 live POs).
        The api/v2.0 purchaseOrders entity holds only non-posted orders anyway,
        so we fetch them all and the caller derives outstanding per line as
        quantity − receivedQuantity (which correctly handles partial receipts)."""
        cid = company_id or self.company_id
        # No $top: in OData $top caps the TOTAL rows (not page size), which would
        # silently truncate. _paginate_v2 follows @odata.nextLink for full coverage.
        url = (
            f"{self.base_url}/companies({cid})/purchaseOrders"
            f"?$expand=purchaseOrderLines"
        )
        return self._paginate_v2(url, "open purchase orders")

    def get_draft_purchase_orders_with_lines(self, company_id: Optional[str] = None
                                              ) -> List[Dict[str, Any]]:
        """Unsent POs only: api/v2.0 purchaseOrders with status Draft and
        lines expanded. Source of truth for CoS draft-PO review — Open /
        Released POs have already been sent to the vendor.

        Same pagination as get_open_purchase_orders_with_lines (no $top).
        Callers should still ignore any non-Draft row if BC's filter is
        loose; the service layer re-checks status."""
        cid = company_id or self.company_id
        url = (
            f"{self.base_url}/companies({cid})/purchaseOrders"
            f"?$filter=status eq 'Draft'"
            f"&$expand=purchaseOrderLines"
        )
        return self._paginate_v2(url, "draft purchase orders")

    def get_draft_purchase_orders(self, company_id: Optional[str] = None
                                   ) -> List[Dict[str, Any]]:
        """Draft purchase-order headers, without lines.

        Same status filter as get_draft_purchase_orders_with_lines. Used when
        the caller only needs the header (requested receipt date, vendor).
        Callers should still ignore a non-Draft row if the filter is loose.
        """
        cid = company_id or self.company_id
        url = (
            f"{self.base_url}/companies({cid})/purchaseOrders"
            f"?$filter=status eq 'Draft'"
        )
        return self._paginate_v2(url, "draft purchase orders")

    def get_purchase_order(self, po_id: str, company_id: Optional[str] = None
                            ) -> Dict[str, Any]:
        """Get a purchase order by system ID (GUID)."""
        cid = company_id or self.company_id
        return self._make_request("GET", f"companies({cid})/purchaseOrders({po_id})")

    def get_purchase_order_with_lines(self, po_id: str, company_id: Optional[str] = None
                                       ) -> Dict[str, Any]:
        """One purchase order by system ID, lines expanded.

        ``get_purchase_order`` does not expand lines. Line edits need them.
        """
        cid = company_id or self.company_id
        return self._make_request(
            "GET",
            f"companies({cid})/purchaseOrders({po_id})?$expand=purchaseOrderLines",
        )

    def get_purchase_order_by_number(self, po_number: str,
                                      company_id: Optional[str] = None
                                      ) -> Optional[Dict[str, Any]]:
        """One purchase order by document number, lines expanded.
        Returns None when BC has no matching PO (any status)."""
        cid = company_id or self.company_id
        safe = (po_number or "").replace("'", "''")
        result = self._make_request(
            "GET",
            f"companies({cid})/purchaseOrders"
            f"?$filter=number eq '{safe}'"
            f"&$expand=purchaseOrderLines",
        )
        rows = result.get("value", [])
        return rows[0] if rows else None

    def set_purchase_order_vendor_order_no(
        self,
        po_number: str,
        vendor_order_no: str,
        company_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Write Vendor Order No. onto a purchase order.

        That is Purchase Header field 66 — the value purchasers see on the
        PO card. The api/v2.0 ``purchaseOrders`` entity does not expose it
        (there is no header PATCH helper for this field on BCClient), so the
        write goes through the published OData page. Default service name is
        ``PurchaseOrder`` (BC page 50) and the field is ``Vendor_Order_No``.
        Override with VENDOR_ACK_BC_ODATA_ENTITY / VENDOR_ACK_BC_ODATA_FIELD
        if the web service was published under another name.

        Raises LookupError when that page has no row for the PO number, and
        requests.HTTPError when the PATCH is rejected. Callers log the
        failure and keep the acknowledgement.
        """
        if not self.odata_url:
            raise RuntimeError("BC OData URL is not configured")
        if not po_number or not vendor_order_no:
            raise ValueError("po_number and vendor_order_no are required")

        token = self._get_access_token()
        company_segment = self._odata_v4_company_segment(company_id)
        entity = settings.VENDOR_ACK_BC_ODATA_ENTITY or "PurchaseOrder"
        field = settings.VENDOR_ACK_BC_ODATA_FIELD or "Vendor_Order_No"
        safe_no = po_number.replace("'", "''")
        list_url = (
            f"{self.odata_url}/{company_segment}/{entity}"
            f"?$filter=No eq '{safe_no}'&$top=5"
        )
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        response = self._http.get(list_url, headers=headers, timeout=60)
        if response.status_code >= 400:
            raise requests.HTTPError(
                f"{response.status_code} reading {entity} for {po_number}: {response.text[:500]}",
                response=response,
            )
        rows = (response.json() or {}).get("value") or []
        row = _prefer_order_row(rows)
        if row is None:
            raise LookupError(
                f"OData {entity} has no purchase order {po_number}. "
                f"Publish BC page 50 as web service '{entity}'."
            )

        edit = row.get("@odata.editLink") or row.get("@odata.id")
        if edit and edit.startswith("http"):
            patch_url = edit
        elif edit:
            patch_url = f"{self.odata_url}/{str(edit).lstrip('/')}"
        else:
            patch_url = (
                f"{self.odata_url}/{company_segment}/{entity}(No='{safe_no}')"
            )
        patch_headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "If-Match": row.get("@odata.etag") or "*",
        }
        patched = self._http.patch(
            patch_url,
            json={field: vendor_order_no},
            headers=patch_headers,
            timeout=60,
        )
        if patched.status_code >= 400:
            raise requests.HTTPError(
                f"{patched.status_code} setting {field} on {po_number}: {patched.text[:500]}",
                response=patched,
            )
        logger.info(
            "Set %s=%s on purchase order %s via OData %s",
            field, vendor_order_no, po_number, entity,
        )
        if patched.content:
            try:
                return patched.json()
            except ValueError:
                pass
        return {"number": po_number, field: vendor_order_no}

    def release_purchase_order(self, po_id: str, company_id: Optional[str] = None
                               ) -> Dict[str, Any]:
        """Release one purchase order. Does not receive or invoice it.

        api/v2.0 ``purchaseOrders`` (page 30066 "APIV2 - Purchase Orders")
        publishes ``ReceiveAndInvoice`` only, and that page is
        ``Extensible = false``. Page 50's Release button is not
        ``[ServiceEnabled]``, so the ``PurchaseOrder`` web service used for
        Vendor Order No. cannot release either.

        This POSTs ``Microsoft.NAV.Release`` on API page
        ``OPENDC API PO Release`` (publisher ``opendc``, group
        ``purchasing``, version ``v1.0``). ``po_id`` is the purchase header
        system id, the same id ``purchaseOrders`` returns.

        Raises ``PurchaseOrderReleaseNotPublished`` when that page or action
        is missing, and ``requests.HTTPError`` when Business Central rejects
        the release. Callers decide whether an "already released" message is
        a no-op.
        """
        if not (po_id or "").strip():
            raise ValueError("po_id is required")
        cid = company_id or self.company_id
        if not cid:
            raise RuntimeError("BC company id is not configured")
        base = (settings.PO_RELEASE_BC_API_URL or "").strip().rstrip("/")
        if not base:
            base = (settings.bc_purchasing_api_url or "").rstrip("/")
        if not base:
            raise RuntimeError("BC purchasing API URL is not configured")
        url = (
            f"{base}/companies({cid})/purchaseOrders({po_id})"
            f"/{PURCHASE_ORDER_RELEASE_ACTION}"
        )
        token = self._get_access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        logger.info(
            "Releasing purchase order %s via %s",
            po_id, PURCHASE_ORDER_RELEASE_ACTION,
        )
        response = self._http.post(url, headers=headers, timeout=120)
        if response.status_code >= 400:
            message = _bc_error_message(response)
            if response.status_code == 404 or _release_action_missing(message):
                raise PurchaseOrderReleaseNotPublished(
                    message or f"HTTP {response.status_code}",
                    status_code=response.status_code,
                )
            raise requests.HTTPError(
                f"{response.status_code} releasing purchase order {po_id}: {message}",
                response=response,
            )
        if not response.content:
            return {}
        try:
            body = response.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    def _purchasing_receive_base(self) -> str:
        base = (settings.PO_RECEIVE_BC_API_URL or "").strip().rstrip("/")
        if not base:
            base = (settings.bc_purchasing_api_url or "").rstrip("/")
        if not base:
            raise RuntimeError("BC purchasing API URL is not configured")
        return base

    def _post_purchase_receive_action(
        self,
        po_id: str,
        action: str,
        payload: Dict[str, Any],
        company_id: Optional[str] = None,
        timeout: int = 120,
    ) -> Dict[str, Any]:
        """POST one bound action on page OPENDC API PO Receive.

        Raises ``PurchaseOrderReceiveNotPublished`` when that page or action
        is missing, and ``requests.HTTPError`` when Business Central rejects
        the call. Does not call api/v2.0 ``receiveAndInvoice``.
        """
        if not (po_id or "").strip():
            raise ValueError("po_id is required")
        cid = company_id or self.company_id
        if not cid:
            raise RuntimeError("BC company id is not configured")
        url = (
            f"{self._purchasing_receive_base()}/companies({cid})/"
            f"{PURCHASE_ORDER_RECEIVE_ENTITY}({po_id})/{action}"
        )
        token = self._get_access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        logger.info("Purchase order %s action %s", po_id, action)
        response = self._http.post(url, headers=headers, json=payload, timeout=timeout)
        if response.status_code >= 400:
            message = _bc_error_message(response)
            if response.status_code == 404 or _release_action_missing(message):
                raise PurchaseOrderReceiveNotPublished(
                    message or f"HTTP {response.status_code}",
                    status_code=response.status_code,
                )
            raise requests.HTTPError(
                f"{response.status_code} {action} on purchase order {po_id}: {message}",
                response=response,
            )
        if not response.content:
            return {}
        try:
            body = response.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    def find_posted_purchase_receipt(
        self,
        po_id: str,
        vendor_shipment_no: str,
        company_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Look up a posted receipt by vendor shipment number. Does not post.

        The body is the receive page. ``postedReceiptNo`` is blank when this
        order has no receipt with that packing slip.
        """
        return self._post_purchase_receive_action(
            po_id,
            PURCHASE_ORDER_RECEIPT_LOOKUP_ACTION,
            {"vendorShipmentNo": vendor_shipment_no or ""},
            company_id=company_id,
            timeout=60,
        )

    def receive_purchase_order(
        self,
        po_id: str,
        vendor_shipment_no: str,
        lines_json: str,
        company_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Receive the lines in ``lines_json``. Does not invoice or email.

        ``lines_json`` is a JSON array of ``{"lineNo", "qty"}``. The page
        posts with Receive true and Invoice false. A repeat vendor shipment
        number returns the existing receipt (``idempotent`` true).
        """
        return self._post_purchase_receive_action(
            po_id,
            PURCHASE_ORDER_RECEIVE_ACTION,
            {
                "vendorShipmentNo": vendor_shipment_no or "",
                "linesJson": lines_json,
            },
            company_id=company_id,
            timeout=120,
        )

    def get_purchase_order_pdf(self, po_id: str, company_id: Optional[str] = None
                                ) -> bytes:
        """
        Download the PDF for a purchase order using BC's built-in PDF generation.

        Same two-step flow as get_quote_pdf:
        1. GET .../purchaseOrders({id})/pdfDocument → metadata with mediaReadLink
        2. GET that mediaReadLink URL → binary PDF bytes

        Args:
            po_id: The BC purchase order ID (GUID)
            company_id: Optional company ID

        Returns:
            PDF file content as bytes
        """
        cid = company_id or self.company_id
        endpoint = f"companies({cid})/purchaseOrders({po_id})/pdfDocument"

        result = self._make_request("GET", endpoint)

        doc = result.get("value", [result])[0] if result.get("value") else result
        content_url = (
            doc.get("content@odata.mediaReadLink")
            or doc.get("pdfDocumentContent@odata.mediaReadLink")
        )

        if not content_url:
            raise ValueError(f"No PDF mediaReadLink returned for purchase order {po_id}")

        logger.info(f"Fetching purchase order PDF from: {content_url}")
        pdf_bytes = self._fetch_raw_url(content_url)

        if not pdf_bytes:
            raise ValueError(f"Empty PDF content for purchase order {po_id}")

        logger.info(f"Downloaded PDF for purchase order {po_id} ({len(pdf_bytes)} bytes)")
        return pdf_bytes

    # ==================== Purchase Invoices ====================
    # Unlike salesOrders/purchaseOrders, this v2.0 entity is NOT restricted to
    # non-posted documents — it also returns posted invoices (status Open/Paid),
    # which is what makes get_purchase_invoices_with_lines useful as a GL-coding
    # history source (see invoice_matching_service). Creating a new invoice
    # here always lands in status 'Draft' — BC's own posting step is untouched,
    # so this never bypasses "hold off on posting".

    def create_purchase_invoice(self, invoice_data: Dict[str, Any],
                                 company_id: Optional[str] = None) -> Dict[str, Any]:
        """Create a new purchase invoice (lands in status 'Draft'). Requires
        at minimum vendorId. vendorInvoiceNumber should be set for duplicate
        detection against future invoices from the same vendor."""
        cid = company_id or self.company_id
        result = self._make_request(
            "POST",
            f"companies({cid})/purchaseInvoices",
            json=invoice_data
        )
        logger.info(f"Created purchase invoice: {result.get('number', 'N/A')}")
        return result

    def add_purchase_invoice_line(self, invoice_id: str, line_data: Dict[str, Any],
                                   company_id: Optional[str] = None) -> Dict[str, Any]:
        """Add a line to a purchase invoice. line_data must set lineType to
        'Item' (with lineObjectNumber = item no) or 'Account' (with
        lineObjectNumber = GL account no)."""
        cid = company_id or self.company_id
        result = self._make_request(
            "POST",
            f"companies({cid})/purchaseInvoices({invoice_id})/purchaseInvoiceLines",
            json=line_data
        )
        return result

    def delete_purchase_invoice(self, invoice_id: str, company_id: Optional[str] = None) -> bool:
        """Delete a draft purchase invoice (e.g. to retract a bad auto-create)."""
        cid = company_id or self.company_id
        self._make_request(
            "DELETE",
            f"companies({cid})/purchaseInvoices({invoice_id})",
            headers={"If-Match": "*"},
        )
        return True

    def find_purchase_invoice_by_vendor_invoice_number(
        self, vendor_id: str, vendor_invoice_number: str, company_id: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Duplicate-detection safety net: does BC already have an invoice
        from this vendor with this vendor invoice number (in any status)?
        Local DB dedup (see IncomingInvoice) is the primary check; this
        catches invoices entered by a human outside the AI pipeline."""
        cid = company_id or self.company_id
        safe_no = vendor_invoice_number.replace("'", "''")
        result = self._make_request(
            "GET",
            f"companies({cid})/purchaseInvoices"
            f"?$filter=vendorId eq {vendor_id} and vendorInvoiceNumber eq '{safe_no}'"
        )
        rows = result.get("value", [])
        return rows[0] if rows else None

    def get_purchase_invoices_with_lines(self, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """ALL posted purchase invoices (Open/Paid) with lines expanded —
        the source for GL-account history mining (invoice_matching_service
        picks the per-vendor majority Account-line code).

        Full pagination, not a capped $top: verified live (2026-08-21) that
        a $top=1000 + $orderby=postingDate desc window silently excluded a
        real vendor (UPAM, 40 consistent Account-line postings) simply
        because they hadn't invoiced within that recent window — a capped
        "recent" sample understates history for lower-frequency vendors.
        Filtered to status Open/Paid (excludes Draft, which has no real
        postingDate — BC's null-date sentinel — and isn't posted history
        anyway). Result is cached by the caller (1h TTL); this is a heavy
        pull, not meant to run per-invoice."""
        cid = company_id or self.company_id
        url = (
            f"{self.base_url}/companies({cid})/purchaseInvoices"
            f"?$filter=status eq 'Open' or status eq 'Paid'"
            f"&$expand=purchaseInvoiceLines"
        )
        return self._paginate_v2(url, "posted purchase invoices (GL history)")

    # ==================== Sales Orders ====================

    def get_open_sales_orders_with_lines(self, company_id: Optional[str] = None,
                                          top: int = 100) -> List[Dict[str, Any]]:
        """All open sales orders with their lines expanded. This is the demand
        source for the purchasing engine — each un-shipped line is outstanding
        committed demand against stock.

        Same caveat as the PO helper: the header `fullyShipped` flag isn't
        reliable (`fullyShipped eq false` returned only 6 of ~37 live SOs), so
        we fetch all non-posted orders and derive outstanding per line as
        quantity − shippedQuantity."""
        cid = company_id or self.company_id
        url = (  # no $top — see note on the PO helper
            f"{self.base_url}/companies({cid})/salesOrders"
            f"?$expand=salesOrderLines"
        )
        return self._paginate_v2(url, "open sales orders")

    def get_purchase_receipts_with_lines(self, company_id: Optional[str] = None,
                                          top: int = 100) -> List[Dict[str, Any]]:
        """All posted purchase receipts with lines expanded — the actual
        received-goods history (date, vendor, qty, real unit cost per item).
        Used for last-purchase intelligence in the purchasing tool."""
        cid = company_id or self.company_id
        url = (  # no $top — see note on get_open_purchase_orders_with_lines
            f"{self.base_url}/companies({cid})/purchaseReceipts"
            f"?$expand=purchaseReceiptLines"
            f"&$select=number,orderNumber,postingDate,vendorNumber,vendorName"
        )
        return self._paginate_v2(url, "purchase receipts")

    def list_purchase_receipt_headers(self, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Posted purchase-receipt headers. Read-only.

        ``orderNumber`` is the purchase order. No line expand, no date
        filter, no ``$top``. Used to mark a purchase order received.
        """
        cid = company_id or self.company_id
        url = (
            f"{self.base_url}/companies({cid})/purchaseReceipts"
            f"?$select=number,orderNumber,postingDate,vendorNumber,vendorName"
        )
        return self._paginate_v2(url, "purchase receipt headers", strict=True)

    def _paginate_v2(self, url: str, label: str, *, strict: bool = False) -> List[Dict[str, Any]]:
        """Follow @odata.nextLink through a v2.0 collection, returning all rows.

        ``strict`` raises instead of returning a short list. The order board
        uses that so a failed page cannot look like a complete set.
        """
        out: List[Dict[str, Any]] = []
        pages = 0
        while url:
            pages += 1
            if pages > 500:
                message = f"BC pagination for {label} exceeded 500 pages"
                logger.error(message)
                if strict:
                    raise RuntimeError(message)
                break
            token = self._get_access_token()
            resp = self._http.get(
                url,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=60,
            )
            if resp.status_code >= 400:
                message = f"BC API error fetching {label}: {resp.status_code} {resp.text[:300]}"
                logger.error(message)
                if strict:
                    raise RuntimeError(message)
                break
            data = resp.json()
            out.extend(data.get("value", []))
            url = data.get("@odata.nextLink")
        logger.info(f"Fetched {len(out)} {label} from BC (paginated)")
        return out

    def list_all_sales_orders(self, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Every sales order on api/v2.0 ``salesOrders``. Read-only.

        No ``$filter``, no ``$top``, and no ``fullyShipped`` clause. Posted
        orders leave this entity; everything still on it is returned.
        ``@odata.nextLink`` is followed. Lines are expanded so shipped
        status can be read from quantities. ``fullyShipped`` is not reliable
        on this tenant.
        """
        cid = company_id or self.company_id
        url = (
            f"{self.base_url}/companies({cid})/salesOrders"
            f"?$expand=salesOrderLines"
        )
        return self._paginate_v2(url, "sales orders", strict=True)

    def list_all_purchase_orders(self, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Every purchase order on api/v2.0 ``purchaseOrders``. Read-only.

        No status or date filter and no ``$top``. Lines are expanded.
        Posted purchase orders leave this entity.
        """
        cid = company_id or self.company_id
        url = (
            f"{self.base_url}/companies({cid})/purchaseOrders"
            f"?$expand=purchaseOrderLines"
        )
        return self._paginate_v2(url, "purchase orders", strict=True)

    def list_sales_order_work_descriptions(self, company_id: Optional[str] = None) -> Dict[str, str]:
        """Sales order number to Work Description. Read-only.

        Failures are logged and returned as an empty map so an older caller
        does not crash. ``read_order_board_work_descriptions`` also returns
        the error string for the sync summary.
        """
        found, _error = self.read_order_board_work_descriptions(company_id)
        return found

    def read_order_board_work_descriptions(
        self, company_id: Optional[str] = None
    ) -> tuple:
        """``(number -> text, error)``. Error is None when the read worked.

        The published field on this tenant is ``WorkDescription``. The
        underscored name returns HTTP 400, which used to be swallowed.
        A 400 tries the other name once. Nothing is written.
        """
        if not self.odata_url:
            return {}, "odata url is not configured"
        entity = settings.ORDER_BOARD_SO_ODATA_ENTITY or "SalesOrder"
        primary = settings.ORDER_BOARD_WORK_DESCRIPTION_FIELD or "WorkDescription"
        alternate = "Work_Description" if primary != "Work_Description" else "WorkDescription"
        fields = [primary] if primary == alternate else [primary, alternate]
        try:
            company_segment = self._odata_v4_company_segment(company_id)
        except Exception as exc:
            logger.warning("Work Description company lookup failed: %s", exc)
            return {}, str(exc)
        last_error = "failed"
        for field in fields:
            found, error = self._read_odata_field_map(company_segment, entity, field)
            if error is None:
                return found, None
            last_error = error
            if "400" not in error and "property" not in error.lower():
                break
        logger.warning("Work Description read failed: %s", last_error)
        return {}, last_error

    def list_purchase_order_cards(self, company_id: Optional[str] = None) -> tuple:
        """PurchaseOrderCard rows, or ``([], error)``. Read-only.

        api/v2.0 purchaseOrders does not publish Your Reference or
        Vendor Order No. Those live on the OData card.
        """
        if not self.odata_url:
            return [], "odata url is not configured"
        try:
            company_segment = self._odata_v4_company_segment(company_id)
        except Exception as exc:
            logger.warning("PurchaseOrderCard company lookup failed: %s", exc)
            return [], str(exc)
        select = "No,Your_Reference,Vendor_Order_No,Promised_Receipt_Date,Expected_Receipt_Date,Status"
        url = (
            f"{self.odata_url}/{company_segment}/PurchaseOrderCard"
            f"?$select={select}"
        )
        found: List[Dict[str, Any]] = []
        try:
            token = self._get_access_token()
            pages = 0
            while url:
                pages += 1
                if pages > 500:
                    break
                resp = self._http.get(
                    url,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                    timeout=60,
                )
                if resp.status_code >= 400:
                    detail = (resp.text or "")[:300]
                    logger.warning("PurchaseOrderCard HTTP %s: %s", resp.status_code, detail)
                    return [], f"HTTP {resp.status_code}: {detail}"
                data = resp.json()
                found.extend(data.get("value") or [])
                url = data.get("@odata.nextLink")
        except Exception as exc:
            logger.warning("PurchaseOrderCard read failed: %s", exc)
            return [], str(exc)
        return found, None

    def _read_odata_field_map(self, company_segment: str, entity: str, field: str) -> tuple:
        url = f"{self.odata_url}/{company_segment}/{entity}?$select=No,{field}"
        found: Dict[str, str] = {}
        try:
            token = self._get_access_token()
            pages = 0
            while url:
                pages += 1
                if pages > 500:
                    break
                resp = self._http.get(
                    url,
                    headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                    timeout=60,
                )
                if resp.status_code >= 400:
                    detail = (resp.text or "")[:300]
                    return {}, f"HTTP {resp.status_code}: {detail}"
                data = resp.json()
                for row in data.get("value") or []:
                    number = str(row.get("No") or row.get("number") or "").strip()
                    text = row.get(field)
                    if number and text:
                        found[number] = text if isinstance(text, str) else str(text)
                url = data.get("@odata.nextLink")
        except Exception as exc:
            return {}, str(exc)
        return found, None

    # ==================== Sales Orders (legacy) ====================

    def get_sales_orders(self, company_id: Optional[str] = None, top: int = 100,
                         status_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get list of sales orders"""
        cid = company_id or self.company_id
        endpoint = f"companies({cid})/salesOrders?$top={top}"
        if status_filter:
            endpoint += f"&$filter=status eq '{status_filter}'"
        result = self._make_request("GET", endpoint)
        return result.get("value", [])

    def get_sales_order(self, order_id: str, company_id: Optional[str] = None) -> Dict[str, Any]:
        """Get specific sales order"""
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/salesOrders({order_id})")
        return result

    def get_sales_order_by_number(self, order_number: str, company_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Get sales order by document number"""
        cid = company_id or self.company_id
        safe = (order_number or "").replace("'", "''")
        result = self._make_request(
            "GET",
            f"companies({cid})/salesOrders?$filter=number eq '{safe}'"
        )
        orders = result.get("value", [])
        return orders[0] if orders else None

    def create_sales_order(self, order_data: Dict[str, Any], company_id: Optional[str] = None) -> Dict[str, Any]:
        """Create new sales order"""
        cid = company_id or self.company_id
        result = self._make_request(
            "POST",
            f"companies({cid})/salesOrders",
            json=order_data
        )
        logger.info(f"Created sales order: {result.get('number', 'N/A')}")
        return result

    def update_sales_order(self, order_id: str, order_data: Dict[str, Any],
                          company_id: Optional[str] = None) -> Dict[str, Any]:
        """Update existing sales order"""
        cid = company_id or self.company_id
        # Need to get etag for PATCH
        current = self.get_sales_order(order_id, cid)
        etag = current.get("@odata.etag")
        headers = {"If-Match": etag} if etag else {}
        result = self._make_request(
            "PATCH",
            f"companies({cid})/salesOrders({order_id})",
            json=order_data,
            headers=headers
        )
        return result

    # ==================== Sales Order Lines ====================

    def get_order_lines(self, order_id: str, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get lines for a sales order"""
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/salesOrders({order_id})/salesOrderLines")
        return result.get("value", [])

    def get_sales_invoice_lines(self, invoice_id: str, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Posted sales invoice lines. Read-only. Used to seed customer profiles."""
        cid = company_id or self.company_id
        result = self._make_request(
            "GET",
            f"companies({cid})/salesInvoices({invoice_id})/salesInvoiceLines",
        )
        return result.get("value", [])

    def add_order_line(self, order_id: str, line_data: Dict[str, Any],
                       company_id: Optional[str] = None) -> Dict[str, Any]:
        """Add line to sales order"""
        cid = company_id or self.company_id
        result = self._make_request(
            "POST",
            f"companies({cid})/salesOrders({order_id})/salesOrderLines",
            json=line_data
        )
        return result

    def delete_order_line(self, order_id: str, line_id: str,
                          company_id: Optional[str] = None) -> bool:
        """DELETE one sales-order line. Callers only use this on unposted orders."""
        cid = company_id or self.company_id
        self._make_request(
            "DELETE",
            f"companies({cid})/salesOrders({order_id})/salesOrderLines({line_id})",
            headers={"If-Match": "*"},
        )
        return True

    # ==================== Quote to Order Conversion ====================

    def convert_quote_to_order(
        self,
        quote_id: str,
        company_id: Optional[str] = None,
        *,
        allow_manual_fallback: bool = True,
    ) -> Dict[str, Any]:
        """
        Convert a sales quote to a sales order.

        Tries makeOrder first. If BC rejects it (e.g. requestedDeliveryDate
        not on the v2.0 salesQuotes entity), falls back to manually creating
        a sales order and copying all quote lines.

        ``allow_manual_fallback=False`` stops after makeOrder. The purchase
        order trigger uses that so a failed makeOrder stays a review item
        instead of being rebuilt by copying lines.

        Args:
            quote_id: The BC sales quote ID (GUID)
            company_id: Optional company ID

        Returns:
            The newly created sales order
        """
        cid = company_id or self.company_id

        try:
            result = self._make_request(
                "POST",
                f"companies({cid})/salesQuotes({quote_id})/Microsoft.NAV.makeOrder"
            )
            logger.info(f"Converted quote {quote_id} to order via makeOrder: {result.get('number', 'N/A')}")
            return result
        except Exception as e:
            error_msg = str(e)
            if not allow_manual_fallback:
                raise
            if "delivery" not in error_msg.lower() and "Requested" not in error_msg:
                raise  # Not the delivery date issue, re-raise

        # Fallback: create order manually with delivery date set
        logger.info(f"makeOrder failed (delivery date), creating order manually from quote {quote_id}")
        return self._manual_quote_to_order(quote_id, cid)

    def _manual_quote_to_order(self, quote_id: str, company_id: str) -> Dict[str, Any]:
        """
        Manually convert a quote to an order by creating a new sales order,
        copying all quote lines, then deleting the quote.

        This bypasses makeOrder's limitation where requestedDeliveryDate
        cannot be set on the salesQuotes v2.0 entity.
        """
        from datetime import datetime, timedelta

        # 1. Get the quote header
        quote = self.get_sales_quote(quote_id, company_id)
        quote_number = quote.get("number", "")

        # 2. Create order with delivery date (6 weeks out)
        delivery_date = (datetime.utcnow() + timedelta(weeks=6)).strftime("%Y-%m-%d")
        order_data = {
            "customerId": quote.get("customerId"),
            "externalDocumentNumber": quote.get("externalDocumentNumber", ""),
            "requestedDeliveryDate": delivery_date,
        }
        order = self.create_sales_order(order_data, company_id)
        order_id, order_number = order["id"], order.get("number", "")
        logger.info(f"Created sales order {order_number} with delivery date {delivery_date}")

        # 3. Copy quote lines to order, carrying over each line's Output flag
        # (door-package headers etc.) — fetched before the quote is deleted.
        # Without this, every rebuilt order loses its door-package subtotal
        # grouping and prints fully itemized (see set_order_line_output).
        output_map = self.get_quote_output_map(quote_number, company_id) if quote_number else {}
        quote_lines = sorted(self.get_quote_lines(quote_id, company_id), key=lambda l: l.get("sequence") or 0)
        for ql in quote_lines:
            line_data = {}
            if ql.get("lineType") == "Comment":
                line_data = {
                    "lineType": "Comment",
                    "description": ql.get("description", ""),
                }
            else:
                line_data = {
                    "lineType": ql.get("lineType", "Item"),
                    "lineObjectNumber": ql.get("lineObjectNumber", ""),
                    "description": ql.get("description", ""),
                    "quantity": ql.get("quantity", 0),
                }
                if ql.get("unitPrice"):
                    line_data["unitPrice"] = ql["unitPrice"]

            try:
                added_line = self.add_order_line(order_id, line_data, company_id)
            except Exception as line_err:
                logger.warning(f"Failed to copy quote line to order: {line_err}")
                continue

            if output_map.get(ql.get("sequence")) and added_line.get("sequence"):
                try:
                    self.set_order_line_output(order_number, added_line["sequence"], output=True)
                except Exception as out_err:
                    logger.warning(f"Failed to carry Output flag onto order line: {out_err}")

        # 4. Delete the original quote (it's been converted)
        try:
            self.delete_sales_quote(quote_id, company_id)
            logger.info(f"Deleted original quote {quote_id} after manual conversion")
        except Exception as del_err:
            logger.warning(f"Could not delete quote {quote_id} after conversion: {del_err}")

        # 5. Return the order (re-fetch to get totals)
        return self.get_sales_order(order_id, company_id)

    # ==================== Shipments ====================

    def get_sales_shipments(self, company_id: Optional[str] = None, top: int = 100) -> List[Dict[str, Any]]:
        """Get list of posted sales shipments"""
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/salesShipments?$top={top}")
        return result.get("value", [])

    def get_sales_shipment(self, shipment_id: str, company_id: Optional[str] = None) -> Dict[str, Any]:
        """Get specific sales shipment"""
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/salesShipments({shipment_id})")
        return result

    def get_shipments_for_order(self, order_number: str, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get shipments related to a sales order"""
        cid = company_id or self.company_id
        result = self._make_request(
            "GET",
            f"companies({cid})/salesShipments?$filter=orderNumber eq '{order_number}'"
        )
        return result.get("value", [])

    def ship_sales_order(self, order_id: str, company_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Ship a sales order using the ship bound action.
        Creates a posted shipment from the order.

        Args:
            order_id: The BC sales order ID (GUID)
            company_id: Optional company ID

        Returns:
            Result of ship action
        """
        cid = company_id or self.company_id
        result = self._make_request(
            "POST",
            f"companies({cid})/salesOrders({order_id})/Microsoft.NAV.ship"
        )
        logger.info(f"Shipped order {order_id}")
        return result

    def ship_and_invoice(self, order_id: str, company_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Ship and invoice a sales order in one action.
        Creates both posted shipment and posted invoice.

        Args:
            order_id: The BC sales order ID (GUID)
            company_id: Optional company ID

        Returns:
            Result of shipAndInvoice action
        """
        cid = company_id or self.company_id
        result = self._make_request(
            "POST",
            f"companies({cid})/salesOrders({order_id})/Microsoft.NAV.shipAndInvoice"
        )
        logger.info(f"Shipped and invoiced order {order_id}")
        return result

    # ==================== Sales Invoices ====================

    def get_sales_invoices(self, company_id: Optional[str] = None, top: int = 100,
                          status_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get list of sales invoices (draft and posted)"""
        cid = company_id or self.company_id
        endpoint = f"companies({cid})/salesInvoices?$top={top}"
        if status_filter:
            endpoint += f"&$filter=status eq '{status_filter}'"
        result = self._make_request("GET", endpoint)
        return result.get("value", [])

    def get_sales_invoice(self, invoice_id: str, company_id: Optional[str] = None) -> Dict[str, Any]:
        """Get specific sales invoice"""
        cid = company_id or self.company_id
        result = self._make_request("GET", f"companies({cid})/salesInvoices({invoice_id})")
        return result

    def get_sales_invoice_by_number(self, invoice_number: str,
                                     company_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """One sales invoice by document number, any status."""
        cid = company_id or self.company_id
        safe = (invoice_number or "").replace("'", "''")
        result = self._make_request(
            "GET",
            f"companies({cid})/salesInvoices?$filter=number eq '{safe}'",
        )
        rows = result.get("value", [])
        return rows[0] if rows else None

    def get_purchase_invoice_by_number(self, invoice_number: str,
                                        company_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """One purchase invoice by document number, any status."""
        cid = company_id or self.company_id
        safe = (invoice_number or "").replace("'", "''")
        result = self._make_request(
            "GET",
            f"companies({cid})/purchaseInvoices?$filter=number eq '{safe}'",
        )
        rows = result.get("value", [])
        return rows[0] if rows else None

    def get_invoices_for_order(self, order_number: str, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get invoices related to a sales order"""
        cid = company_id or self.company_id
        result = self._make_request(
            "GET",
            f"companies({cid})/salesInvoices?$filter=orderNumber eq '{order_number}'"
        )
        return result.get("value", [])

    def create_sales_invoice(self, invoice_data: Dict[str, Any], company_id: Optional[str] = None) -> Dict[str, Any]:
        """Create a draft sales invoice"""
        cid = company_id or self.company_id
        result = self._make_request(
            "POST",
            f"companies({cid})/salesInvoices",
            json=invoice_data
        )
        logger.info(f"Created sales invoice: {result.get('number', 'N/A')}")
        return result

    def post_sales_invoice(self, invoice_id: str, company_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Post a draft sales invoice to the general ledger.

        This action finalizes the invoice - it cannot be edited after posting.

        Args:
            invoice_id: The BC sales invoice ID (GUID)
            company_id: Optional company ID

        Returns:
            The posted invoice
        """
        cid = company_id or self.company_id
        result = self._make_request(
            "POST",
            f"companies({cid})/salesInvoices({invoice_id})/Microsoft.NAV.post"
        )
        logger.info(f"Posted invoice {invoice_id}")
        return result

    # ==================== API Discovery ====================

    def discover_custom_apis(self, company_id: Optional[str] = None) -> Dict[str, List[str]]:
        """
        Discover available API endpoints in BC, including custom APIs.

        Useful for finding production order endpoints and other custom pages.

        Returns:
            Dict with 'standard' and 'custom' endpoint lists
        """
        cid = company_id or self.company_id
        discovered = {
            "standard": [],
            "custom": [],
            "production": []
        }

        # Standard v2.0 endpoints to test
        standard_endpoints = [
            "companies", "customers", "vendors", "items",
            "salesQuotes", "salesOrders", "salesInvoices", "salesShipments",
            "purchaseOrders", "purchaseInvoices",
            "generalLedgerEntries", "accounts", "dimensions"
        ]

        # Common production order endpoint patterns
        production_endpoints = [
            "productionOrders",
            "prodOrders",
            "manufacturingOrders",
            "productionBOMHeaders",
            "routings",
            "workCenters",
            "machineCenters"
        ]

        # Test standard endpoints
        for endpoint in standard_endpoints:
            try:
                self._make_request("GET", f"companies({cid})/{endpoint}?$top=1")
                discovered["standard"].append(endpoint)
            except Exception:
                pass  # Endpoint doesn't exist or no access

        # Test production endpoints
        for endpoint in production_endpoints:
            try:
                self._make_request("GET", f"companies({cid})/{endpoint}?$top=1")
                discovered["production"].append(endpoint)
                logger.info(f"Found production endpoint: {endpoint}")
            except Exception:
                pass

        logger.info(f"API Discovery complete. Standard: {len(discovered['standard'])}, "
                    f"Production: {len(discovered['production'])}")

        return discovered

    def get_metadata(self, company_id: Optional[str] = None) -> str:
        """
        Get API metadata (OData $metadata) which lists all available entities.

        Returns:
            XML metadata string
        """
        token = self._get_access_token()
        cid = company_id or self.company_id
        url = f"{self.base_url}/companies({cid})/$metadata"

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/xml"
        }

        response = self._http.get(url, headers=headers)
        response.raise_for_status()
        return response.text

    # ==================== Test Connection ====================

    def test_connection(self) -> bool:
        """Test BC API connectivity"""
        try:
            companies = self.get_companies()
            logger.info(f"✅ BC connection successful. Found {len(companies)} companies.")
            return True
        except Exception as e:
            logger.error(f"❌ BC connection failed: {e}")
            return False

    # ==================== Customer-Filtered Queries (Customer Portal) ====================

    def get_customer_quotes(self, bc_customer_id: str, company_id: Optional[str] = None,
                           top: int = 100) -> List[Dict[str, Any]]:
        """
        Get all sales quotes for a specific customer.

        Follows ``@odata.nextLink`` so a customer with more than one page is
        not truncated at ``$top``. Failures raise ``BCClientError`` instead of
        returning an empty list.

        Args:
            bc_customer_id: The BC customer ID
            company_id: Optional company ID
            top: Unused. Kept so existing callers stay compatible.

        Returns:
            List of sales quotes for the customer
        """
        cid = company_id or self.company_id
        safe_id = str(bc_customer_id or "").replace("'", "''")
        url = (
            f"{self.base_url}/companies({cid})/salesQuotes"
            f"?$filter=customerId eq {safe_id}&$orderby=documentDate desc"
        )
        try:
            return self._paginate_v2(url, "customer sales quotes", strict=True)
        except Exception as exc:
            raise BCClientError(f"Business Central customer quotes failed: {exc}") from exc

    def get_customer_orders(self, bc_customer_id: str, company_id: Optional[str] = None,
                           top: int = 100) -> List[Dict[str, Any]]:
        """
        Get all sales orders for a specific customer.

        Args:
            bc_customer_id: The BC customer ID
            company_id: Optional company ID

        Returns:
            List of sales orders for the customer
        """
        cid = company_id or self.company_id
        result = self._make_request(
            "GET",
            f"companies({cid})/salesOrders?$filter=customerId eq {bc_customer_id}&$top={top}&$orderby=orderDate desc"
        )
        return result.get("value", [])

    def get_customer_invoices(self, bc_customer_id: str, company_id: Optional[str] = None,
                             top: int = 100) -> List[Dict[str, Any]]:
        """
        Get all sales invoices for a specific customer.

        Args:
            bc_customer_id: The BC customer ID
            company_id: Optional company ID

        Returns:
            List of sales invoices for the customer
        """
        cid = company_id or self.company_id
        result = self._make_request(
            "GET",
            f"companies({cid})/salesInvoices?$filter=customerId eq {bc_customer_id}&$top={top}&$orderby=invoiceDate desc"
        )
        return result.get("value", [])

    def get_customer_shipments(self, bc_customer_id: str, company_id: Optional[str] = None,
                              top: int = 100) -> List[Dict[str, Any]]:
        """
        Get all sales shipments for a specific customer.

        Args:
            bc_customer_id: The BC customer ID
            company_id: Optional company ID

        Returns:
            List of sales shipments for the customer
        """
        cid = company_id or self.company_id
        # Note: Shipments may need to be filtered differently based on BC setup
        # This filters by sellToCustomerNumber if available
        result = self._make_request(
            "GET",
            f"companies({cid})/salesShipments?$filter=customerId eq {bc_customer_id}&$top={top}&$orderby=shipmentDate desc"
        )
        return result.get("value", [])

    def get_customer_order_details(self, order_id: str, bc_customer_id: str,
                                   company_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """
        Get sales order details with verification that it belongs to the customer.

        Args:
            order_id: The BC sales order ID (GUID)
            bc_customer_id: The BC customer ID for verification
            company_id: Optional company ID

        Returns:
            Sales order details or None if not found/not owned by customer
        """
        cid = company_id or self.company_id

        try:
            order = self.get_sales_order(order_id, cid)
        except BCNotFoundError:
            return None
        except BCClientError:
            raise
        except requests.HTTPError as exc:
            raise map_bc_http_error(exc.response, url=str(getattr(exc, "request", "") or "")) from exc

        # Verify customer ownership
        if order.get("customerId") != bc_customer_id:
            logger.warning(f"Customer {bc_customer_id} attempted to access order {order_id} belonging to another customer")
            return None

        # Get order lines
        lines = self.get_order_lines(order_id, cid)
        order["lines"] = lines

        # Get related shipments by order number
        order_number = order.get("number")
        if order_number:
            shipments = self.get_shipments_for_order(order_number, cid)
            order["shipments"] = shipments

            # Get related invoices
            invoices = self.get_invoices_for_order(order_number, cid)
            order["invoices"] = invoices

        return order

    # ==================== Picking / Activity (custom API) ====================
    # Backed by AL API pages 70134-70140 in the Upwardor_BC_Repos extension
    # (source vendored at bc-extension/picking-api/). These live under
    # api/upwardor/picking/v1.0, NOT api/v2.0, so they need their own base URL.
    #
    # Every method here returns [] rather than raising when the extension is not
    # deployed - callers treat "no picking data" as an empty result, not an outage.

    def _picking_api(
        self,
        entity_set: str,
        odata_filter: Optional[str] = None,
        order_by: Optional[str] = None,
        company_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """GET a picking custom-API collection, following @odata.nextLink."""
        if not self.picking_api_url:
            logger.warning("BC picking API URL not configured; returning no rows")
            return []

        cid = company_id or self.company_id
        url = f"{self.picking_api_url}/companies({cid})/{entity_set}"

        params = []
        if odata_filter:
            params.append(f"$filter={odata_filter}")
        if order_by:
            params.append(f"$orderby={order_by}")
        if params:
            url += "?" + "&".join(params)

        out: List[Dict[str, Any]] = []
        while url:
            token = self._get_access_token()
            resp = self._http.get(
                url,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=60,
            )
            if resp.status_code == 404:
                # Extension not deployed to this environment. Distinct from an
                # empty collection, which returns 200 with value: [].
                self._picking_api_deployed = False
                logger.warning(
                    "Picking API not deployed (404 on %s). "
                    "Deploy AL pages 70134-70140 to the %s environment.",
                    entity_set, settings.BC_ENVIRONMENT,
                )
                return []
            if resp.status_code >= 400:
                logger.error(
                    "BC picking API error on %s: %s %s",
                    entity_set, resp.status_code, resp.text[:300],
                )
                return []

            self._picking_api_deployed = True
            data = resp.json()
            out.extend(data.get("value", []))
            url = data.get("@odata.nextLink")

        logger.info("Fetched %d rows from picking/%s", len(out), entity_set)
        return out

    def picking_api_available(self) -> bool:
        """Whether the picking extension answered on the last call.

        None (never called) is treated as available so callers do not report a
        false outage before the first request.
        """
        if not self.picking_api_url:
            return False
        return self._picking_api_deployed is not False

    @staticmethod
    def _odata_date(value: date) -> str:
        """OData V4 Edm.Date literal - unquoted, YYYY-MM-DD."""
        return value.isoformat()

    def get_activity_time_logs(
        self,
        from_date: Optional[date] = None,
        to_date: Optional[date] = None,
        employee_no: Optional[str] = None,
        activity_type: Optional[str] = None,
        company_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Labour minutes per employee per customer batch.

        NOTE granularity: sourceNo/sourceLineNo are currently written as ''/0 by
        the AL call sites, so rows attribute to (employee x customer x activity
        type x date) - NOT to a sales order or line.
        """
        clauses = []
        if from_date:
            clauses.append(f"activityDate ge {self._odata_date(from_date)}")
        if to_date:
            clauses.append(f"activityDate le {self._odata_date(to_date)}")
        if employee_no:
            clauses.append(f"employeeNo eq '{employee_no}'")
        if activity_type:
            clauses.append(f"activityType eq '{activity_type}'")

        return self._picking_api(
            "activityTimeLogs",
            odata_filter=" and ".join(clauses) if clauses else None,
            order_by="activityDate desc,entryNo desc",
            company_id=company_id,
        )

    def get_activity_pause_logs(
        self,
        activity_entry_nos: Optional[List[int]] = None,
        open_only: bool = False,
        company_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Downtime records. open_only returns pauses that have not ended yet."""
        clauses = []
        if activity_entry_nos:
            ors = " or ".join(f"activityEntryNo eq {n}" for n in activity_entry_nos)
            clauses.append(f"({ors})")
        if open_only:
            clauses.append("pauseEnd eq null")

        return self._picking_api(
            "activityPauseLogs",
            odata_filter=" and ".join(clauses) if clauses else None,
            company_id=company_id,
        )

    def get_picking_queue(self, company_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """LIVE picking queue. Rows are deleted on post - this is never history."""
        return self._picking_api(
            "pickingQueue", order_by="pickingDate,customerNo", company_id=company_id
        )

    def get_picking_entries(
        self, sales_order_no: Optional[str] = None, company_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """LIVE per-line picking checklist — what's still outstanding to pick,
        right now, for one or all open sales orders. Backed by page 70141
        (pickingEntries), NOT the same as get_picking_queue()'s order-level
        pickingQueue — this carries item-level detail (outstandingQuantity,
        qtyPicked) that pickingQueue does not. Rows are deleted on post, same
        transience as pickingQueue — this is never history, use
        get_posted_picking_sessions()/postedPickingLines for that.
        """
        odata_filter = f"salesOrderNo eq '{sales_order_no}'" if sales_order_no else None
        return self._picking_api(
            "pickingEntries",
            odata_filter=odata_filter,
            order_by="salesOrderNo,salesLineNo",
            company_id=company_id,
        )

    def get_picker_sessions(
        self, active_only: bool = True, company_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Who is signed in right now."""
        odata_filter = "status eq 'Active' and archived eq false" if active_only else None
        return self._picking_api(
            "pickerSessions", odata_filter=odata_filter, company_id=company_id
        )

    def get_posted_picking_sessions(
        self,
        from_date: Optional[date] = None,
        to_date: Optional[date] = None,
        company_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Durable throughput history, one row per customer batch.

        WARNING: pickingDurationMinutes is LABOUR-minutes (summed across pickers),
        not wall-clock. Wall-clock is pickingEnd - pickingStart.
        """
        clauses = []
        if from_date:
            clauses.append(f"postingDate ge {self._odata_date(from_date)}")
        if to_date:
            clauses.append(f"postingDate le {self._odata_date(to_date)}")

        return self._picking_api(
            "postedPickingSessions",
            odata_filter=" and ".join(clauses) if clauses else None,
            order_by="postingDate desc,entryNo desc",
            company_id=company_id,
        )

    def get_posted_picking_lines(
        self,
        session_entry_no: Optional[int] = None,
        sales_order_no: Optional[str] = None,
        company_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Per-line picker/loader attribution from the archive."""
        clauses = []
        if session_entry_no is not None:
            clauses.append(f"sessionEntryNo eq {session_entry_no}")
        if sales_order_no:
            clauses.append(f"salesOrderNo eq '{sales_order_no}'")

        return self._picking_api(
            "postedPickingLines",
            odata_filter=" and ".join(clauses) if clauses else None,
            company_id=company_id,
        )


# Global BC client instance
bc_client = BusinessCentralClient()
