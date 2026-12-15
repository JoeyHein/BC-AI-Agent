"""
Microsoft Graph API Email Client for BC AI Agent
Uses Application Permissions for automated email monitoring
"""

import logging
from typing import Optional, Dict, List, Any
from datetime import datetime, timedelta
import msal
import requests

from app.config import settings

logger = logging.getLogger(__name__)


class GraphEmailClient:
    """Microsoft Graph API client for email operations with Application permissions"""

    def __init__(self):
        self.tenant_id = settings.GRAPH_TENANT_ID
        self.client_id = settings.GRAPH_CLIENT_ID
        self.client_secret = settings.GRAPH_CLIENT_SECRET

        self._token: Optional[str] = None
        self._token_expires_at: Optional[datetime] = None

        # MSAL Confidential Client for application permissions
        self.app: Optional[msal.ConfidentialClientApplication] = None

        if all([self.tenant_id, self.client_id, self.client_secret]):
            self._initialize_msal()
        else:
            logger.warning("Graph API credentials not configured. Email client will not authenticate.")

    def _initialize_msal(self):
        """Initialize MSAL application"""
        authority = f"https://login.microsoftonline.com/{self.tenant_id}"
        self.app = msal.ConfidentialClientApplication(
            self.client_id,
            authority=authority,
            client_credential=self.client_secret
        )
        logger.info("MSAL application initialized for Graph API")

    def _get_access_token(self) -> str:
        """Get valid access token (with caching)"""
        # Check if we have a valid cached token
        if self._token and self._token_expires_at:
            if datetime.utcnow() < self._token_expires_at - timedelta(minutes=5):
                return self._token

        # Acquire new token
        if not self.app:
            raise ValueError("MSAL app not initialized. Check Graph API credentials.")

        scope = ["https://graph.microsoft.com/.default"]

        result = self.app.acquire_token_for_client(scopes=scope)

        if "access_token" in result:
            self._token = result["access_token"]
            # Tokens typically expire in 1 hour
            self._token_expires_at = datetime.utcnow() + timedelta(seconds=result.get("expires_in", 3600))
            logger.info("Successfully acquired Graph API access token")
            return self._token
        else:
            error = result.get("error")
            error_description = result.get("error_description")
            logger.error(f"Failed to acquire Graph token: {error} - {error_description}")
            raise Exception(f"Authentication failed: {error}")

    def _make_request(self, method: str, endpoint: str, **kwargs) -> Dict[str, Any]:
        """Make authenticated request to Graph API"""
        token = self._get_access_token()

        headers = kwargs.pop("headers", {})
        headers["Authorization"] = f"Bearer {token}"
        headers["Content-Type"] = "application/json"

        url = f"https://graph.microsoft.com/v1.0/{endpoint}"

        logger.debug(f"{method.upper()} {url}")

        response = requests.request(method, url, headers=headers, **kwargs)

        if response.status_code >= 400:
            logger.error(f"Graph API error {response.status_code}: {response.text}")
            response.raise_for_status()

        return response.json() if response.content else {}

    # ==================== Email Operations ====================

    def get_inbox_emails(self, user_email: str, max_count: int = 50,
                         filter_query: Optional[str] = None) -> List[Dict[str, Any]]:
        """Get emails from user's inbox

        Args:
            user_email: User's email address (joey@opendc.ca)
            max_count: Maximum number of emails to retrieve
            filter_query: Optional OData filter query

        Returns:
            List of email messages
        """
        endpoint = f"users/{user_email}/mailFolders/inbox/messages"
        params = {
            "$top": max_count,
            "$orderby": "receivedDateTime desc"
        }

        if filter_query:
            params["$filter"] = filter_query

        result = self._make_request(
            "GET", endpoint, params=params,
            headers={"Prefer": 'outlook.body-content-type="text"'},
        )
        return result.get("value", [])

    def get_email_by_id(self, user_email: str, message_id: str) -> Dict[str, Any]:
        """Get specific email by ID"""
        endpoint = f"users/{user_email}/messages/{message_id}"
        return self._make_request("GET", endpoint)

    def get_unread_emails(self, user_email: str, max_count: int = 50) -> List[Dict[str, Any]]:
        """Get unread emails from inbox"""
        filter_query = "isRead eq false"
        return self.get_inbox_emails(user_email, max_count, filter_query)

    def get_recent_emails(self, user_email: str, hours: int = 24, max_count: int = 50) -> List[Dict[str, Any]]:
        """Get emails received in the last N hours"""
        cutoff_date = datetime.utcnow() - timedelta(hours=hours)
        filter_query = f"receivedDateTime ge {cutoff_date.isoformat()}Z"
        return self.get_inbox_emails(user_email, max_count, filter_query)

    def mark_as_read(self, user_email: str, message_id: str) -> bool:
        """Mark email as read"""
        endpoint = f"users/{user_email}/messages/{message_id}"
        try:
            self._make_request("PATCH", endpoint, json={"isRead": True})
            logger.info(f"Marked email {message_id} as read")
            return True
        except Exception as e:
            logger.error(f"Failed to mark email as read: {e}")
            return False

    def move_to_folder(self, user_email: str, message_id: str, folder_id: str) -> bool:
        """Move email to a folder"""
        endpoint = f"users/{user_email}/messages/{message_id}/move"
        try:
            self._make_request("POST", endpoint, json={"destinationId": folder_id})
            logger.info(f"Moved email {message_id} to folder {folder_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to move email: {e}")
            return False

    def create_folder(self, user_email: str, folder_name: str, parent_folder_id: Optional[str] = None) -> Optional[str]:
        """Create a new mail folder

        Returns:
            Folder ID if successful, None otherwise
        """
        if parent_folder_id:
            endpoint = f"users/{user_email}/mailFolders/{parent_folder_id}/childFolders"
        else:
            endpoint = f"users/{user_email}/mailFolders"

        try:
            result = self._make_request("POST", endpoint, json={"displayName": folder_name})
            folder_id = result.get("id")
            logger.info(f"Created folder '{folder_name}': {folder_id}")
            return folder_id
        except Exception as e:
            logger.error(f"Failed to create folder: {e}")
            return None

    def get_message_attachments(
        self,
        user_email: str,
        message_id: str,
        *,
        cap_bytes: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """List an email's attachments, with content included for fileAttachments.

        Graph inlines `contentBytes` (base64) directly on the attachment
        resource for regular file attachments under its size cap — no second
        fetch needed. Reference/item attachments (linked cloud files, another
        message) come back without contentBytes and are skipped by callers
        that need the actual bytes (e.g. invoice PDF extraction).

        ``cap_bytes`` is opt-in. The quote inbox passes 8 MB so a large file
        is listed and not downloaded. Other callers keep this single request.
        """
        endpoint = f"users/{user_email}/messages/{message_id}/attachments"
        if cap_bytes is None:
            result = self._make_request("GET", endpoint)
            return result.get("value", [])

        listed = self._make_request(
            "GET", endpoint,
            params={"$select": "id,name,contentType,size,isInline"},
        )
        items = []
        for att in listed.get("value", []):
            size = att.get("size") or 0
            if size > cap_bytes:
                att = dict(att)
                att["contentBytes"] = None
                att["skipped"] = "too_large"
                items.append(att)
                continue
            att_id = att.get("id")
            if not att_id:
                items.append(att)
                continue
            try:
                full = self._make_request(
                    "GET",
                    f"users/{user_email}/messages/{message_id}/attachments/{att_id}",
                )
            except Exception:
                logger.exception("Could not download attachment %s on %s", att_id, message_id)
                skipped = dict(att)
                skipped["contentBytes"] = None
                skipped["skipped"] = "fetch_failed"
                items.append(skipped)
                continue
            items.append(full)
        return items

    def get_folders(self, user_email: str) -> List[Dict[str, Any]]:
        """Get all mail folders"""
        endpoint = f"users/{user_email}/mailFolders"
        result = self._make_request("GET", endpoint)
        return result.get("value", [])

    def find_folder_by_name(self, user_email: str, folder_name: str) -> Optional[Dict[str, Any]]:
        """Find folder by display name"""
        folders = self.get_folders(user_email)
        for folder in folders:
            if folder.get("displayName") == folder_name:
                return folder
        return None

    # ==================== Draft Operations ====================

    def create_draft_reply(self, user_email: str, message_id: str, reply_content: str) -> Optional[str]:
        """Create a draft reply to an email

        Args:
            user_email: User's email address
            message_id: ID of email to reply to
            reply_content: HTML content of the reply

        Returns:
            Draft message ID if successful, None otherwise
        """
        endpoint = f"users/{user_email}/messages/{message_id}/createReply"

        try:
            result = self._make_request("POST", endpoint)
            draft_id = result.get("id")

            # Update draft with content
            if draft_id:
                update_endpoint = f"users/{user_email}/messages/{draft_id}"
                self._make_request("PATCH", update_endpoint, json={"body": {
                    "contentType": "HTML",
                    "content": reply_content
                }})

            logger.info(f"Created draft reply {draft_id} for message {message_id}")
            return draft_id
        except Exception as e:
            logger.error(f"Failed to create draft reply: {e}")
            return None

    @staticmethod
    def _recipients(addrs: Any) -> List[Dict[str, Any]]:
        if not addrs:
            return []
        if isinstance(addrs, str):
            addrs = [addrs]
        return [{"emailAddress": {"address": a}} for a in addrs]

    @staticmethod
    def _file_attachments(attachments: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
        import base64

        if not attachments:
            return []
        return [
            {
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": att["name"],
                "contentType": att.get("content_type", "application/octet-stream"),
                "contentBytes": base64.b64encode(att["content_bytes"]).decode("ascii"),
            }
            for att in attachments
        ]

    def _message_payload(
        self,
        to: Any,
        subject: str,
        html_body: str,
        attachments: Optional[List[Dict[str, Any]]] = None,
        cc: Optional[Any] = None,
    ) -> Dict[str, Any]:
        message: Dict[str, Any] = {
            "subject": subject,
            "body": {"contentType": "HTML", "content": html_body},
            "toRecipients": self._recipients(to),
        }
        if cc:
            message["ccRecipients"] = self._recipients(cc)
        file_attachments = self._file_attachments(attachments)
        if file_attachments:
            message["attachments"] = file_attachments
        return message

    def create_draft_with_attachment(
        self,
        mailbox: str,
        to: Any,
        subject: str,
        html_body: str,
        attachments: Optional[List[Dict[str, Any]]] = None,
        cc: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Save an unsent message in the mailbox Drafts folder.

        Graph createMessage: POST /users/{mailbox}/mailFolders/drafts/messages.
        The well-known `drafts` folder is where Outlook shows unsent mail.
        This does not call sendMail or /messages/{id}/send.

        `attachments` matches send_mail: {"name", "content_bytes", "content_type"}.
        Returns the Graph message resource (id, webLink, isDraft).
        """
        message = self._message_payload(to, subject, html_body, attachments, cc)
        endpoint = f"users/{mailbox}/mailFolders/drafts/messages"
        result = self._make_request("POST", endpoint, json=message)
        if result.get("isDraft") is False:
            raise RuntimeError(
                f"Graph saved message {result.get('id')} in {mailbox} but isDraft is false"
            )
        logger.info(
            "Saved Outlook draft %s in %s Drafts (not sent) subject=%r",
            result.get("id"), mailbox, subject,
        )
        return result

    def send_reply(
        self,
        mailbox: str,
        message_id: str,
        html_body: str,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[str]:
        """Send a reply on an existing thread. Called only after a person approves.

        createReply makes an unsent draft. The body and files are written
        onto that draft, then /send is called. This is not used while a
        message is only sitting in the approval queue.
        """
        created = self._make_request(
            "POST", f"users/{mailbox}/messages/{message_id}/createReply",
        )
        draft_id = created.get("id")
        if not draft_id:
            raise RuntimeError("Graph did not return a reply draft")
        try:
            self._make_request(
                "PATCH",
                f"users/{mailbox}/messages/{draft_id}",
                json={"body": {"contentType": "HTML", "content": html_body}},
            )
            for attachment in self._file_attachments(attachments):
                self._make_request(
                    "POST",
                    f"users/{mailbox}/messages/{draft_id}/attachments",
                    json=attachment,
                )
            self._make_request("POST", f"users/{mailbox}/messages/{draft_id}/send")
        except Exception:
            self._delete_unsent(mailbox, draft_id)
            raise
        logger.info("Sent reply %s on message %s from %s", draft_id, message_id, mailbox)
        return draft_id

    def _delete_unsent(self, mailbox: str, draft_id: str) -> None:
        """Remove a reply draft that was created but not sent."""
        try:
            self._make_request("DELETE", f"users/{mailbox}/messages/{draft_id}")
        except Exception:
            logger.exception("Could not delete unsent reply draft %s", draft_id)

    # ==================== Sending ====================

    def send_mail(
        self,
        from_email: str,
        to: Any,
        subject: str,
        html_body: str,
        attachments: Optional[List[Dict[str, Any]]] = None,
        cc: Optional[Any] = None,
    ) -> bool:
        """Send an email via Graph from a mailbox the app can send as.

        Requires the Mail.Send application permission. `to`/`cc` accept a single
        address or a list. `attachments` is a list of
        {"name", "content_bytes": bytes, "content_type"}.
        """
        message = self._message_payload(to, subject, html_body, attachments, cc)
        endpoint = f"users/{from_email}/sendMail"
        self._make_request("POST", endpoint, json={"message": message, "saveToSentItems": True})
        logger.info(f"Sent email '{subject}' from {from_email} to {to}")
        return True

    # ==================== SharePoint / OneDrive file publish ====================

    def upload_drive_file(self, drive_id: str, item_path: str, content: bytes) -> str:
        """Overwrite a file in a SharePoint/OneDrive drive, returning its webUrl.

        Simple PUT to /content (fine for files < 4 MB — the planning workbook is
        tens of KB). Overwriting the same path keeps the shared link constant so
        the document is always "the latest". Requires the Files.ReadWrite.All or
        Sites.Selected (with write granted on the site) application permission on
        the Graph app registration — NOT included by the mail-only grant, so this
        raises until that permission is added in Azure.
        """
        token = self._get_access_token()
        path = item_path.strip("/")
        url = f"https://graph.microsoft.com/v1.0/drives/{drive_id}/root:/{path}:/content"
        resp = requests.put(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/octet-stream",
            },
            data=content,
            timeout=120,
        )
        if resp.status_code >= 400:
            logger.error(f"Graph drive upload failed {resp.status_code}: {resp.text[:400]}")
            resp.raise_for_status()
        item = resp.json() if resp.content else {}
        web_url = item.get("webUrl", "")
        logger.info(f"Uploaded planning workbook to drive {drive_id}:/{path}")
        return web_url

    def download_drive_file(self, drive_id: str, item_path: str) -> Optional[bytes]:
        """Download a file from a SharePoint/OneDrive drive by path.

        Returns the raw bytes, or None if the file does not exist yet (404) —
        the read-back path treats "no file yet" as "no edits to read", not an
        error, so the first-ever run has nothing to merge.
        """
        token = self._get_access_token()
        path = item_path.strip("/")
        url = f"https://graph.microsoft.com/v1.0/drives/{drive_id}/root:/{path}:/content"
        resp = requests.get(
            url, headers={"Authorization": f"Bearer {token}"}, timeout=120
        )
        if resp.status_code == 404:
            logger.info(f"Drive file {drive_id}:/{path} not found — nothing to read back")
            return None
        if resp.status_code >= 400:
            logger.error(f"Graph drive download failed {resp.status_code}: {resp.text[:400]}")
            resp.raise_for_status()
        return resp.content

    def list_messages_since(self, user_email: str, folder: str, since_iso: str) -> List[Dict[str, Any]]:
        """Messages in one folder since an ISO time. Follows @odata.nextLink.

        ``folder`` is ``sentitems`` or ``inbox``. Read-only. Caps at 20 pages.
        """
        safe_folder = "sentitems" if folder == "sentitems" else "inbox"
        stamp = "sentDateTime" if safe_folder == "sentitems" else "receivedDateTime"
        url = (
            f"https://graph.microsoft.com/v1.0/users/{user_email}/mailFolders/{safe_folder}/messages"
            f"?$select=id,subject,bodyPreview,sentDateTime,receivedDateTime,from,toRecipients,webLink,hasAttachments"
            f"&$orderby={stamp} desc&$filter={stamp} ge {since_iso}&$top=50"
        )
        out: List[Dict[str, Any]] = []
        pages = 0
        while url and pages < 20:
            pages += 1
            token = self._get_access_token()
            response = requests.get(
                url,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=60,
            )
            if response.status_code >= 400:
                logger.error("Graph folder %s HTTP %s", safe_folder, response.status_code)
                response.raise_for_status()
            data = response.json()
            out.extend(data.get("value") or [])
            url = data.get("@odata.nextLink")
        return out

    def search_sent_items(self, user_email: str, phrase: str) -> List[Dict[str, Any]]:
        """Sent Items that name ``phrase``. No date lookback. Read-only.

        A body-only search ranks recent planning digests first and hides an
        older ``Purchase Order PO-00xxxx``. The subject query is run as well,
        and each query follows ``@odata.nextLink`` (no date filter).
        """
        safe = (phrase or "").replace('"', "").strip()
        if not safe:
            return []
        found: List[Dict[str, Any]] = []
        seen = set()
        for query in (f"subject:{safe}", safe):
            for message in self._search_folder(user_email, "sentitems", query):
                message_id = message.get("id")
                if message_id in seen:
                    continue
                seen.add(message_id)
                found.append(message)
        return found

    def _search_folder(self, user_email: str, folder: str, query: str) -> List[Dict[str, Any]]:
        """One Graph $search with no date filter. Follows nextLink, capped at 8 pages."""
        safe_folder = "sentitems" if folder == "sentitems" else "inbox"
        stamp = "sentDateTime" if safe_folder == "sentitems" else "receivedDateTime"
        url = (
            f"https://graph.microsoft.com/v1.0/users/{user_email}/mailFolders/{safe_folder}/messages"
            f'?$search="{query}"&$select=id,subject,bodyPreview,{stamp},from,toRecipients,webLink,hasAttachments&$top=25'
        )
        out: List[Dict[str, Any]] = []
        pages = 0
        while url and pages < 8:
            pages += 1
            token = self._get_access_token()
            response = requests.get(
                url,
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=60,
            )
            if response.status_code >= 400:
                logger.error("Graph %s search HTTP %s", safe_folder, response.status_code)
                response.raise_for_status()
            data = response.json()
            out.extend(data.get("value") or [])
            url = data.get("@odata.nextLink")
        return out

    def search_messages(self, user_email: str, folder: str, phrase: str) -> List[Dict[str, Any]]:
        """Inbox or Sent Items that mention ``phrase``. No date lookback. Read-only."""
        if folder == "sentitems":
            return self.search_sent_items(user_email, phrase)
        safe = (phrase or "").replace('"', "").strip()
        if not safe:
            return []
        return self._search_folder(user_email, "inbox", safe)

    def list_attachments(self, user_email: str, message_id: str) -> List[Dict[str, Any]]:
        """Attachment names and Graph ids. The file bytes stay in the mailbox."""
        url = (
            f"https://graph.microsoft.com/v1.0/users/{user_email}/messages/{message_id}/attachments"
            "?$select=id,name,contentType,size"
        )
        token = self._get_access_token()
        response = requests.get(
            url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=60,
        )
        if response.status_code >= 400:
            logger.error("Graph attachments HTTP %s", response.status_code)
            response.raise_for_status()
        refs = []
        for item in (response.json() or {}).get("value") or []:
            attachment_id = item.get("id") or ""
            refs.append({
                "name": item.get("name") or "",
                "id": attachment_id,
                "contentType": item.get("contentType") or "",
                "size": item.get("size"),
                "reference": f"graph://{user_email}/{message_id}/{attachment_id}",
            })
        return refs

    # ==================== Sent Items ====================

    def get_sent_emails(self, user_email: str, days_back: int = 90, max_count: int = 100) -> List[Dict[str, Any]]:
        """Get sent emails for learning user's writing style

        Args:
            user_email: User's email address
            days_back: Number of days to look back
            max_count: Maximum number of emails

        Returns:
            List of sent email messages
        """
        cutoff_date = datetime.utcnow() - timedelta(days=days_back)
        endpoint = f"users/{user_email}/mailFolders/sentitems/messages"

        params = {
            "$top": max_count,
            "$orderby": "sentDateTime desc",
            "$filter": f"sentDateTime ge {cutoff_date.isoformat()}Z"
        }

        result = self._make_request("GET", endpoint, params=params)
        return result.get("value", [])

    # ==================== Test Connection ====================

    def test_connection(self, user_email: str) -> bool:
        """Test Graph API connectivity"""
        try:
            inbox = self.get_inbox_emails(user_email, max_count=1)
            logger.info(f"✅ Graph API connection successful for {user_email}")
            return True
        except Exception as e:
            logger.error(f"❌ Graph API connection failed: {e}")
            return False


# Global Graph client instance
graph_client = GraphEmailClient()
