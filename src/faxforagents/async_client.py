"""The asynchronous client. The same surface as ``client.Client``, every method awaited.

Kept in step with ``client.py`` by ``tests/test_surface.py``, which compares the two method sets and
their signatures. When you change one, change the other.

    from faxforagents import AsyncClient

    async with AsyncClient() as ffa:             # reads FAXFORAGENTS_API_KEY
        doc = await ffa.documents.create(text="Hello from an agent.")
        quote = await ffa.quotes.create(document_id=doc.id, to="+15550000001")
        fax = await ffa.faxes.create(quote_id=quote.id)
        fax = await ffa.faxes.wait(fax.id)
        print(fax.state, fax.evidence)
"""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
import warnings
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx

from faxforagents import models as m
from faxforagents._http import AsyncHttp, Settings, apaginate
from faxforagents.client import (
    form_fields,
    guess_content_type,
    one_time_file,
    requirement_file,
    token_header,
)
from faxforagents.errors import ConflictError

TERMINAL_STATES = frozenset({"delivered", "partial", "failed", "unknown"})


class _Resource:
    def __init__(self, http: AsyncHttp) -> None:
        self._h = http


class Identity(_Resource):
    async def me(self) -> m.Me:
        """Who the key is: organization, project, environment, scopes. Scope: any."""
        return await self._h.request("GET", "/v1/me", model=m.Me)

    async def list_api_keys(self) -> m.ApiKeyList:
        """Keys of the organization, metadata only. Scope: key:admin."""
        return await self._h.request("GET", "/v1/api-keys", model=m.ApiKeyList)

    async def create_api_key(
        self,
        label: str,
        *,
        environment: str = "test",
        scopes: list[str] | None = None,
        expires_in_days: int | None = None,
        connected_app: bool | None = None,
        idempotency_key: str | None = None,
        project_id: str | None = None,
    ) -> m.ApiKeyWithSecret:
        """Create a key. The secret is in the answer once. Scope: key:admin.

        ``connected_app=True`` marks the key as one a connected app uses over stdio, such as the Gemini CLI
        extension: the organization's auto-send setting binds it like an OAuth connection. The answer and
        ``list_api_keys`` carry the flag. Needs API 1.12.0; older servers refuse the field.

        ``project_id`` binds the key to one project. It then sees and creates only that project's faxes,
        documents, numbers, inbox and usage, and the answer reads ``project_bound`` true. Needs API 1.22.0."""
        body: dict[str, Any] = {
            "label": label,
            "environment": environment,
            "scopes": scopes,
            "expires_in_days": expires_in_days,
        }
        if connected_app is not None:
            body["connected_app"] = connected_app
        if project_id is not None:
            body["project_id"] = project_id
        return await self._h.request(
            "POST", "/v1/api-keys", model=m.ApiKeyWithSecret, json=body, idempotency_key=idempotency_key
        )

    async def rotate_api_key(self, key_id: str, *, idempotency_key: str | None = None) -> m.ApiKeyWithSecret:
        """A new secret. The old one works 24 more hours. Scope: key:admin.

        A key that expired cannot be rotated. It raises ``ConflictError`` with ``details["reason"]``
        ``key_expired``. Create a new key to replace it."""
        return await self._h.request(
            "POST", f"/v1/api-keys/{key_id}/rotate", model=m.ApiKeyWithSecret, idempotency_key=idempotency_key
        )

    async def revoke_api_key(self, key_id: str, *, idempotency_key: str | None = None) -> m.Deleted:
        """Revoke a key at once. Scope: key:admin."""
        return await self._h.request(
            "DELETE", f"/v1/api-keys/{key_id}", model=m.Deleted, idempotency_key=idempotency_key
        )


class Documents(_Resource):
    async def create(
        self,
        *,
        upload_id: str | None = None,
        text: str | None = None,
        markdown: str | None = None,
        html: str | None = None,
        filename: str | None = None,
        idempotency_key: str | None = None,
    ) -> m.Document:
        """An immutable document from one of upload_id, text, markdown or html. HTML is rendered with
        scripts off and no network, at most 2 MiB. Scope: document:write."""
        body = m.DocumentCreate(
            upload_id=upload_id, text=text, markdown=markdown, html=html, filename=filename
        )
        return await self._h.request(
            "POST", "/v1/documents", model=m.Document, json=body, idempotency_key=idempotency_key
        )

    async def create_upload(
        self,
        *,
        filename: str,
        size_bytes: int,
        content_type: str | None = None,
        idempotency_key: str | None = None,
    ) -> m.UploadSession:
        """Open an upload session with a signed PUT URL (25 MiB, one hour). ``content_type`` is
        application/pdf, image/png, image/jpeg or image/tiff. Left out, the API reads the type from
        the filename and the session says which it took. A filename of another format is refused
        here with ``unsupported_format``. Scope: document:write."""
        body = m.UploadCreate(filename=filename, size_bytes=size_bytes, content_type=content_type)
        return await self._h.request(
            "POST", "/v1/uploads", model=m.UploadSession, json=body, idempotency_key=idempotency_key
        )

    async def put_upload_content(
        self, upload_url: str, data: bytes, *, content_type: str = "application/pdf"
    ) -> m.UploadSession:
        """Send the bytes to the signed URL from ``create_upload``. No scope, the link is the credential."""
        return await self._h.request(
            "PUT", upload_url, model=m.UploadSession, content=data, headers={"Content-Type": content_type}
        )

    async def complete_upload(
        self, upload_id: str, *, sha256: str | None = None, idempotency_key: str | None = None
    ) -> m.UploadSession:
        """Finalize an upload. The size and, when given, the sha256 are checked. Scope: document:write."""
        body = m.UploadComplete(sha256=sha256)
        return await self._h.request(
            "POST",
            f"/v1/uploads/{upload_id}/complete",
            model=m.UploadSession,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def cancel_upload(self, upload_id: str, *, idempotency_key: str | None = None) -> m.Deleted:
        """Cancel an incomplete upload. Scope: document:write."""
        return await self._h.request(
            "DELETE", f"/v1/uploads/{upload_id}", model=m.Deleted, idempotency_key=idempotency_key
        )

    async def upload(
        self, file: str | Path | bytes, *, filename: str | None = None, content_type: str | None = None
    ) -> m.Document:
        """The whole upload path for a PDF or an image (PNG, JPG or TIFF): create_upload, put the bytes,
        complete with the sha256, create the document. ``content_type`` is read from the filename when
        not given. An image becomes gray letter pages."""
        if isinstance(file, bytes):
            data = file
            name = filename or "document.pdf"
        else:
            path = Path(file)
            data = path.read_bytes()
            name = filename or path.name
        ctype = content_type or guess_content_type(name)
        session = await self.create_upload(filename=name, size_bytes=len(data), content_type=ctype)
        if not session.upload_url:
            raise ConflictError(
                status=409, code="upload_url_missing", message="the upload session carries no upload_url"
            )
        await self.put_upload_content(session.upload_url, data, content_type=ctype)
        await self.complete_upload(session.id, sha256=hashlib.sha256(data).hexdigest())
        return await self.create(upload_id=session.id, filename=name)

    async def list(
        self,
        *,
        source: str | None = None,
        exclude_source: str | None = None,
        q: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> m.DocumentPage:
        """Documents, newest first. ``total`` counts every document that matches. Scope: document:read.

        ``source`` keeps one source: upload, image, text, markdown, html or inbound, the files of received
        faxes. ``exclude_source`` leaves one out. ``q`` finds part of a file name, or of the sender's number
        for a received fax."""
        params = {
            "source": source,
            "exclude_source": exclude_source,
            "q": q,
            "cursor": cursor,
            "limit": limit,
        }
        return await self._h.request("GET", "/v1/documents", model=m.DocumentPage, params=params)

    def iter(
        self,
        *,
        source: str | None = None,
        exclude_source: str | None = None,
        q: str | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[m.Document]:
        """Every document that matches, following next_cursor."""
        params = {"source": source, "exclude_source": exclude_source, "q": q, "limit": limit}
        return apaginate(self.list, params)

    async def get(self, document_id: str) -> m.Document:
        """Hash, pages and validation state. Scope: document:read."""
        return await self._h.request("GET", f"/v1/documents/{document_id}", model=m.Document)

    async def rename(
        self, document_id: str, *, filename: str, idempotency_key: str | None = None
    ) -> m.Document:
        """Give a document a new file name. A name without ``.pdf`` gets it added. Scope: document:write."""
        body = m.DocumentUpdate(filename=filename)
        return await self._h.request(
            "PATCH",
            f"/v1/documents/{document_id}",
            model=m.Document,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def delete(self, document_id: str, *, idempotency_key: str | None = None) -> m.Deleted:
        """Delete the document, its bytes and its previews. Scope: document:write."""
        return await self._h.request(
            "DELETE", f"/v1/documents/{document_id}", model=m.Deleted, idempotency_key=idempotency_key
        )

    async def get_validation(self, document_id: str) -> m.DocumentValidation:
        """Validation warnings. Scope: document:read."""
        return await self._h.request(
            "GET", f"/v1/documents/{document_id}/validation", model=m.DocumentValidation
        )

    async def get_download(self, document_id: str) -> m.SignedUrl:
        """A signed download URL, valid ten minutes. Scope: document:read."""
        return await self._h.request("GET", f"/v1/documents/{document_id}/download", model=m.SignedUrl)

    async def download(self, document_id: str) -> bytes:
        """The document bytes (always a PDF), through a fresh signed URL."""
        link = await self.get_download(document_id)
        data = await self._h.request("GET", link.url)
        return bytes(data)

    async def list_pages(self, document_id: str) -> m.DocumentPages:
        """Rendered pages with signed preview URLs. Scope: document:read."""
        return await self._h.request("GET", f"/v1/documents/{document_id}/pages", model=m.DocumentPages)


class Quotes(_Resource):
    async def create(
        self,
        *,
        document_id: str,
        to: str,
        from_: str | None = None,
        cover: dict[str, str] | None = None,
        quality: str | None = None,
        sender_name: str | None = None,
        delete_after_send: bool | None = None,
        idempotency_key: str | None = None,
    ) -> m.Quote:
        """The exact price of one document to one E.164 destination, valid ten minutes. Scope: fax:quote.

        ``quality`` picks the resolution: standard, fine (the default), superfine or ultra. Same price.

        A test quote is free, and ``live_amount_micro`` says what the same fax costs with a live key. It is
        ``None`` when the rate card changed since the quote, or from a server older than API 1.21.0."""
        body: dict[str, Any] = {"document_id": document_id, "to": to, "from": from_, "cover": cover}
        if quality is not None:
            body["quality"] = quality
        if sender_name is not None:
            body["sender_name"] = sender_name
        if delete_after_send is not None:
            body["delete_after_send"] = delete_after_send
        return await self._h.request(
            "POST", "/v1/fax-quotes", model=m.Quote, json=body, idempotency_key=idempotency_key
        )

    async def get(self, quote_id: str) -> m.Quote:
        """Read a quote. Scope: fax:quote."""
        return await self._h.request("GET", f"/v1/fax-quotes/{quote_id}", model=m.Quote)


class Faxes(_Resource):
    async def create(
        self,
        *,
        quote_id: str,
        approval_id: str | None = None,
        client_reference: str | None = None,
        idempotency_key: str | None = None,
    ) -> m.FaxJob:
        """Send a quoted fax. The answer is queued, never delivered. Poll ``wait``. Scope: fax:send."""
        body = m.FaxCreate(quote_id=quote_id, approval_id=approval_id, client_reference=client_reference)
        return await self._h.request(
            "POST", "/v1/faxes", model=m.FaxJob, json=body, idempotency_key=idempotency_key
        )

    async def list(
        self,
        *,
        state: str | None = None,
        q: str | None = None,
        idempotency_key: str | None = None,
        created_after: str | None = None,
        created_before: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> m.FaxJobPage:
        """Fax jobs, newest first. Scope: fax:read.

        ``q`` finds faxes by destination or by id. Text that starts with ``fax_`` is the start of a job
        id. Anything else is read as a fax number in any spelling. It combines with ``state``.

        ``idempotency_key`` finds the send made with that Idempotency-Key. It is a filter here, not a
        header. An empty result does not prove no fax was sent.

        ``created_after`` and ``created_before`` keep the jobs created in a time range. The start is
        included and the end is left out. Both are ISO 8601, such as ``2026-11-16T00:00:00Z``, and a time
        without an offset is read as UTC. A start after the end raises ``InvalidRequestError``. Every
        filter combines with the others. Needs API 1.21.0.
        """
        params = {
            "state": state,
            "q": q,
            "idempotency_key": idempotency_key,
            "created_after": created_after,
            "created_before": created_before,
            "cursor": cursor,
            "limit": limit,
        }
        return await self._h.request("GET", "/v1/faxes", model=m.FaxJobPage, params=params)

    def iter(
        self,
        *,
        state: str | None = None,
        q: str | None = None,
        created_after: str | None = None,
        created_before: str | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[m.FaxJob]:
        """Every fax job that matches, following next_cursor."""
        filters = {
            "state": state,
            "q": q,
            "created_after": created_after,
            "created_before": created_before,
            "limit": limit,
        }
        return apaginate(self.list, filters)

    async def get(self, fax_id: str) -> m.FaxJob:
        """The job with its evidence once delivered or partial. Scope: fax:read."""
        return await self._h.request("GET", f"/v1/faxes/{fax_id}", model=m.FaxJob)

    async def wait(self, fax_id: str, *, timeout: float = 300.0, interval: float = 2.0) -> m.FaxJob:
        """Poll until the state is delivered, partial, failed or unknown. Returns the last job read."""
        deadline = time.monotonic() + timeout
        job = await self.get(fax_id)
        while job.state not in TERMINAL_STATES and time.monotonic() < deadline:
            await asyncio.sleep(interval)
            job = await self.get(fax_id)
        return job

    async def list_events(self, fax_id: str) -> m.EventPage:
        """Ordered events of one fax. Scope: fax:read."""
        return await self._h.request("GET", f"/v1/faxes/{fax_id}/events", model=m.EventPage)

    async def list_attempts(self, fax_id: str) -> m.AttemptPage:
        """Attempt history. Scope: fax:read."""
        return await self._h.request("GET", f"/v1/faxes/{fax_id}/attempts", model=m.AttemptPage)

    async def get_receipt(self, fax_id: str) -> m.Receipt:
        """Delivery evidence as a receipt. Scope: fax:read."""
        return await self._h.request("GET", f"/v1/faxes/{fax_id}/receipt", model=m.Receipt)

    async def get_receipt_pdf(self, fax_id: str) -> bytes:
        """The same receipt as a one-page PDF. Scope: fax:read."""
        data = await self._h.request("GET", f"/v1/faxes/{fax_id}/receipt.pdf")
        return bytes(data)

    async def cancel(self, fax_id: str, *, idempotency_key: str | None = None) -> m.FaxJob:
        """Cancel while queued, best effort once sending. Scope: fax:cancel."""
        return await self._h.request(
            "POST", f"/v1/faxes/{fax_id}/cancel", model=m.FaxJob, json={}, idempotency_key=idempotency_key
        )


class Webhooks(_Resource):
    async def list(self) -> m.WebhookList:
        """Registered destinations. Scope: webhook:admin."""
        return await self._h.request("GET", "/v1/webhooks", model=m.WebhookList)

    async def create(
        self,
        *,
        url: str,
        description: str | None = None,
        event_types: Sequence[str] | None = None,
        idempotency_key: str | None = None,
        project_id: str | None = None,
    ) -> m.WebhookWithSecret:
        """Register a destination. The secret is in the answer once. Scope: webhook:admin.

        ``project_id`` sends it only the events of that project. Without it the webhook gets every event of
        the organization. Needs API 1.22.0."""
        body = {
            "url": url,
            "description": description,
            "event_types": event_types,
            "project_id": project_id,
        }
        return await self._h.request(
            "POST", "/v1/webhooks", model=m.WebhookWithSecret, json=body, idempotency_key=idempotency_key
        )

    async def update(
        self, webhook_id: str, *, idempotency_key: str | None = None, **changes: Any
    ) -> m.Webhook:
        """Change url, description, event_types or status. Scope: webhook:admin."""
        body = m.WebhookUpdate(**changes)
        return await self._h.request(
            "PATCH", f"/v1/webhooks/{webhook_id}", model=m.Webhook, json=body, idempotency_key=idempotency_key
        )

    async def delete(self, webhook_id: str, *, idempotency_key: str | None = None) -> m.Deleted:
        """Remove a destination. Scope: webhook:admin.

        The deliveries that were waiting for it end at once, as ``failed`` with no next attempt. Every
        delivery to it then reads ``webhook_deleted`` true and cannot be replayed."""
        return await self._h.request(
            "DELETE", f"/v1/webhooks/{webhook_id}", model=m.Deleted, idempotency_key=idempotency_key
        )

    async def rotate_secret(
        self, webhook_id: str, *, idempotency_key: str | None = None
    ) -> m.WebhookWithSecret:
        """A new secret. The old one signs too for 24 hours. Scope: webhook:admin."""
        return await self._h.request(
            "POST",
            f"/v1/webhooks/{webhook_id}/rotate-secret",
            model=m.WebhookWithSecret,
            idempotency_key=idempotency_key,
        )

    async def test(self, webhook_id: str, *, idempotency_key: str | None = None) -> m.Event:
        """Send a signed webhook.test event to the destination. Scope: webhook:admin."""
        return await self._h.request(
            "POST", f"/v1/webhooks/{webhook_id}/test", model=m.Event, json={}, idempotency_key=idempotency_key
        )

    async def list_deliveries(
        self,
        *,
        webhook_id: str | None = None,
        event_id: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> m.DeliveryPage:
        """Delivery attempts. Scope: webhook:admin."""
        params = {"webhook_id": webhook_id, "event_id": event_id, "cursor": cursor, "limit": limit}
        return await self._h.request("GET", "/v1/webhook-deliveries", model=m.DeliveryPage, params=params)

    async def get_delivery(self, delivery_id: str) -> m.DeliveryDetail:
        """One delivery with the headers and the JSON body that were sent. The signing secret is never in
        it. Scope: webhook:admin."""
        return await self._h.request("GET", f"/v1/webhook-deliveries/{delivery_id}", model=m.DeliveryDetail)

    async def replay_delivery(self, delivery_id: str, *, idempotency_key: str | None = None) -> m.Delivery:
        """Deliver the event again with the same event id. Scope: webhook:admin.

        A delivery whose ``webhook_deleted`` is true cannot be replayed. It raises ``ConflictError``
        with ``details["reason"]`` ``webhook_deleted``."""
        return await self._h.request(
            "POST",
            f"/v1/webhook-deliveries/{delivery_id}/replay",
            model=m.Delivery,
            json={},
            idempotency_key=idempotency_key,
        )


class Events(_Resource):
    async def list(
        self, *, type: str | None = None, cursor: str | None = None, limit: int | None = None
    ) -> m.EventPage:
        """Events for reconciliation, oldest first from the cursor. Scope: fax:read."""
        return await self._h.request(
            "GET", "/v1/events", model=m.EventPage, params={"type": type, "cursor": cursor, "limit": limit}
        )

    def iter(self, *, type: str | None = None, limit: int | None = None) -> AsyncIterator[m.Event]:
        """Every event, following next_cursor."""
        return apaginate(self.list, {"type": type, "limit": limit})


class Billing(_Resource):
    async def balance(self) -> m.Balance:
        """Available and held balance of this key's environment. Scope: billing:read.

        ``scope`` is ``organization`` for the wallet itself. An API key bound to a project reads ``project``:
        it never reads the wallet, ``available_micro`` is what the project's budgets leave and ``None``
        without one, and ``budgets`` lists them. Servers send ``scope`` since API 1.22.0."""
        return await self._h.request("GET", "/v1/balance", model=m.Balance)

    async def list_ledger(self, *, cursor: str | None = None, limit: int | None = None) -> m.LedgerPage:
        """Wallet transactions, newest first. Scope: billing:read."""
        return await self._h.request(
            "GET", "/v1/ledger", model=m.LedgerPage, params={"cursor": cursor, "limit": limit}
        )

    def iter_ledger(self, *, limit: int | None = None) -> AsyncIterator[m.LedgerEntry]:
        """Every ledger entry, following next_cursor."""
        return apaginate(self.list_ledger, {"limit": limit})

    async def statement(
        self,
        *,
        type: str | None = None,
        kind: str | None = None,
        from_: str | None = None,
        to: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> m.StatementPage:
        """The wallet statement, newest first: one line per event with the balance after it.
        Scope: billing:read.

        ``type`` keeps the lines of one type, as each line shows it. The types are topup, fax,
        received_fax, number, extraction, release, refund, dispute, credit, adjustment and other.
        ``kind`` is the same filter by its older name. Two different types in both raise
        ``InvalidRequestError``. ``from_`` and ``to`` are UTC days, YYYY-MM-DD, both included.
        ``list_ledger`` stays the double-entry record."""
        params = {"type": type, "kind": kind, "from": from_, "to": to, "cursor": cursor, "limit": limit}
        return await self._h.request("GET", "/v1/statement", model=m.StatementPage, params=params)

    def iter_statement(
        self,
        *,
        type: str | None = None,
        kind: str | None = None,
        from_: str | None = None,
        to: str | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[m.StatementLine]:
        """Every statement line the filters select, following next_cursor."""
        filters = {"type": type, "kind": kind, "from_": from_, "to": to, "limit": limit}
        return apaginate(self.statement, filters)

    async def statement_csv(
        self,
        *,
        type: str | None = None,
        kind: str | None = None,
        from_: str | None = None,
        to: str | None = None,
    ) -> str:
        """The statement as CSV text, every line the filters select in one answer. Scope: billing:read."""
        params = {"type": type, "kind": kind, "from": from_, "to": to}
        data = await self._h.request("GET", "/v1/statement.csv", params=params)
        return bytes(data).decode("utf-8")

    async def get_settings(self) -> m.BillingSettings:
        """Billing settings of the organization. Scope: billing:read."""
        return await self._h.request("GET", "/v1/billing-settings", model=m.BillingSettings)

    async def patch_settings(
        self, *, idempotency_key: str | None = None, **changes: Any
    ) -> m.BillingSettings:
        """Change the billing email or the low-balance threshold. Scope: billing:write."""
        body = m.BillingSettingsPatch(**changes)
        return await self._h.request(
            "PATCH",
            "/v1/billing-settings",
            model=m.BillingSettings,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def create_topup_session(
        self, *, idempotency_key: str | None = None, **fields: Any
    ) -> m.TopupSession:
        """A hosted Checkout to fund the live wallet. Scope: billing:write."""
        body = m.TopupCreate(**fields)
        return await self._h.request(
            "POST", "/v1/topup-sessions", model=m.TopupSession, json=body, idempotency_key=idempotency_key
        )

    async def list_topup_sessions(
        self, *, cursor: str | None = None, limit: int | None = None
    ) -> m.TopupSessionPage:
        """Top-up sessions, newest first. Scope: billing:read."""
        return await self._h.request(
            "GET", "/v1/topup-sessions", model=m.TopupSessionPage, params={"cursor": cursor, "limit": limit}
        )

    def iter_topup_sessions(self, *, limit: int | None = None) -> AsyncIterator[m.TopupSession]:
        """Every top-up session, following next_cursor."""
        return apaginate(self.list_topup_sessions, {"limit": limit})

    async def get_topup_session(
        self, topup_session_id: str, *, check_checkout: bool = False
    ) -> m.TopupSession:
        """Read a top-up session. Scope: billing:read.

        ``check_checkout=True`` also asks Stripe about the hosted Checkout of an open top-up. Its state
        is in ``checkout_status``: ``open``, ``complete``, ``processing`` or ``expired``. ``complete``
        means the person paid, and the wallet is credited when Stripe's event arrives. ``processing``
        means they paid with a method that confirms later, such as a bank debit. ``checkout_status``
        is ``None`` when not asked, for a top-up that is not open, or when Stripe could not be read.
        The read changes nothing. The default, ``False``, sends no query parameter."""
        params = {"check_checkout": True} if check_checkout else None
        return await self._h.request(
            "GET", f"/v1/topup-sessions/{topup_session_id}", model=m.TopupSession, params=params
        )

    async def cancel_topup_session(
        self, topup_session_id: str, *, idempotency_key: str | None = None
    ) -> m.TopupSession:
        """Cancel an open top-up, so nobody can pay its hosted Checkout any more. It reads ``canceled``.
        Scope: billing:write, never an agent key.

        Canceling a setup payment also turns off the auto top-up that waited on it. A top-up already
        canceled or expired comes back as it is. One that was paid, declined or charged off session
        raises ``ConflictError``, with the top-up's status in ``details["status"]``. ``details["reason"]``
        is ``paid`` when the payment came in before the cancel."""
        return await self._h.request(
            "POST",
            f"/v1/topup-sessions/{topup_session_id}/cancel",
            model=m.TopupSession,
            idempotency_key=idempotency_key,
        )

    async def authenticate_topup_session(
        self, topup_session_id: str, *, idempotency_key: str | None = None
    ) -> m.TopupAuthentication:
        """The page where the cardholder confirms an automatic top-up with their bank (3-D Secure).
        Scope: billing:write, never an agent key.

        For a top-up whose ``status`` is ``action_required``. Send a person to ``url`` in a browser: only
        the cardholder can confirm. The wallet is credited once the bank confirms. ``url`` is ``None`` when
        nothing is left to confirm. Any other top-up raises ``ConflictError``. Needs API 1.21.17."""
        return await self._h.request(
            "POST",
            f"/v1/topup-sessions/{topup_session_id}/authenticate",
            model=m.TopupAuthentication,
            idempotency_key=idempotency_key,
        )

    async def get_topup_receipt(self, topup_session_id: str) -> m.PaymentReceipt:
        """The payment receipt of a paid top-up, an automatic one included. ``url`` is the hosted
        receipt. ``pdf_url`` is ``None`` for an automatic top-up, which has no invoice and no PDF.
        ``ConflictError`` while the top-up is not paid. Scope: billing:read."""
        return await self._h.request(
            "GET", f"/v1/topup-sessions/{topup_session_id}/receipt", model=m.PaymentReceipt
        )

    async def list_auto_topups(self) -> m.AutoTopupList:
        """Auto top-up settings. Scope: billing:read."""
        return await self._h.request("GET", "/v1/auto-topups", model=m.AutoTopupList)

    async def create_auto_topup(self, *, idempotency_key: str | None = None, **fields: Any) -> m.AutoTopup:
        """Opt in to auto top-up. Scope: billing:write."""
        body = m.AutoTopupCreate(**fields)
        return await self._h.request(
            "POST", "/v1/auto-topups", model=m.AutoTopup, json=body, idempotency_key=idempotency_key
        )

    async def delete_auto_topup(self, auto_topup_id: str, *, idempotency_key: str | None = None) -> m.Deleted:
        """Turn auto top-up off. Scope: billing:write."""
        return await self._h.request(
            "DELETE", f"/v1/auto-topups/{auto_topup_id}", model=m.Deleted, idempotency_key=idempotency_key
        )

    async def list_budgets(self, *, include_archived: bool | None = None) -> m.BudgetList:
        """Spending caps of this environment. ``include_archived=True`` adds the removed caps that have
        history. Scope: billing:read."""
        params = {"include_archived": include_archived}
        return await self._h.request("GET", "/v1/budgets", model=m.BudgetList, params=params)

    async def create_budget(self, *, idempotency_key: str | None = None, **fields: Any) -> m.Budget:
        """A daily or monthly cap for the organization, a project or an agent. Scope: billing:write."""
        body = m.BudgetCreate(**fields)
        return await self._h.request(
            "POST", "/v1/budgets", model=m.Budget, json=body, idempotency_key=idempotency_key
        )

    async def patch_budget(
        self, budget_id: str, *, idempotency_key: str | None = None, **changes: Any
    ) -> m.Budget:
        """Change a cap's limit or status. Scope: billing:write."""
        body = m.BudgetPatch(**changes)
        return await self._h.request(
            "PATCH", f"/v1/budgets/{budget_id}", model=m.Budget, json=body, idempotency_key=idempotency_key
        )

    async def delete_budget(self, budget_id: str, *, idempotency_key: str | None = None) -> m.BudgetRemoved:
        """Remove a cap. One that never charged a hold is deleted, one with history is archived.
        Scope: billing:write, never an agent key."""
        return await self._h.request(
            "DELETE", f"/v1/budgets/{budget_id}", model=m.BudgetRemoved, idempotency_key=idempotency_key
        )

    async def usage(
        self,
        *,
        from_: str | None = None,
        to: str | None = None,
        group_by: str | None = None,
        project_id: str | None = None,
        agent_id: str | None = None,
    ) -> m.UsageReport:
        """Usage rollups by day or month, direction, destination, project and agent. Scope: billing:read.

        ``group_by`` is a comma-separated subset of ``day``, ``month``, ``direction``, ``route``,
        ``project`` and ``agent``. ``agent_id`` keeps the faxes that agent sent. Grouping or filtering by
        agent counts sent faxes only. ``month`` and ``agent`` need API 1.22.0."""
        params = {
            "from": from_,
            "to": to,
            "group_by": group_by,
            "project_id": project_id,
            "agent_id": agent_id,
        }
        return await self._h.request("GET", "/v1/usage", model=m.UsageReport, params=params)

    async def create_usage_export(
        self, *, idempotency_key: str | None = None, **fields: Any
    ) -> m.UsageExport:
        """Export usage as CSV behind a signed download. Scope: billing:read."""
        body = m.UsageExportCreate(**fields)
        return await self._h.request(
            "POST", "/v1/usage-exports", model=m.UsageExport, json=body, idempotency_key=idempotency_key
        )

    async def get_usage_export(self, export_id: str) -> m.UsageExport:
        """Read a usage export with a fresh link. Scope: billing:read."""
        return await self._h.request("GET", f"/v1/usage-exports/{export_id}", model=m.UsageExport)

    async def list_invoices(self, *, cursor: str | None = None, limit: int | None = None) -> m.InvoicePage:
        """Stripe invoices and receipts as hosted links. Scope: billing:read."""
        return await self._h.request(
            "GET", "/v1/invoices", model=m.InvoicePage, params={"cursor": cursor, "limit": limit}
        )

    def iter_invoices(self, *, limit: int | None = None) -> AsyncIterator[m.Invoice]:
        """Every invoice, following next_cursor."""
        return apaginate(self.list_invoices, {"limit": limit})

    async def get_invoice(self, invoice_id: str) -> m.Invoice:
        """One invoice. Scope: billing:read."""
        return await self._h.request("GET", f"/v1/invoices/{invoice_id}", model=m.Invoice)

    async def get_invoice_receipt(self, invoice_id: str) -> m.PaymentReceipt:
        """The payment receipt of a paid invoice. ``url`` is the hosted receipt. ``ConflictError``
        while the invoice is not paid. Scope: billing:read."""
        return await self._h.request("GET", f"/v1/invoices/{invoice_id}/receipt", model=m.PaymentReceipt)

    async def get_rate(self) -> m.BillingRate:
        """The organization's agreement or coupon rate, with the live prices it gives. ``rate`` is ``None``
        without one. Scope: billing:read. Needs API 1.22.0."""
        return await self._h.request("GET", "/v1/billing-rate", model=m.BillingRate)

    async def create_subscription_checkout(
        self, *, idempotency_key: str | None = None
    ) -> m.SubscriptionCheckout:
        """A hosted Checkout for the Agent workspace subscription. Scope: billing:write.

        ``url`` is Stripe's payment page for the plan. While the plan is active, or a payment page of it is
        still open, this raises ``ConflictError``, so the plan is never paid twice. Its ``reason`` is
        ``plan_active`` or ``checkout_open``. With ``checkout_open``, ``details["url"]`` is the open page."""
        return await self._h.request(
            "POST",
            "/v1/subscriptions/checkout",
            model=m.SubscriptionCheckout,
            json={},
            idempotency_key=idempotency_key,
        )

    async def list_subscriptions(self) -> m.SubscriptionList:
        """Subscriptions and the workspace entitlement. Scope: billing:read.

        ``plan`` says what the Agent workspace gives and where the organization stands with it. It names
        the request limit, the included number, how long records are kept and whether the records export
        is open. It is ``None`` from a server older than API 1.21.0.

        Each subscription names ``cancel_at``, the end date Stripe holds, and ``ends_at``, when the plan ends
        without another charge. ``ends_at`` is ``None`` while the plan renews and once it no longer
        entitles. Both are ``None`` from a server older than API 1.21.2."""
        return await self._h.request("GET", "/v1/subscriptions", model=m.SubscriptionList)

    async def create_portal_session(self, *, idempotency_key: str | None = None) -> m.PortalSession:
        """The Stripe customer portal. Scope: billing:write."""
        return await self._h.request(
            "POST",
            "/v1/billing-portal-sessions",
            model=m.PortalSession,
            json={},
            idempotency_key=idempotency_key,
        )


class Platform(_Resource):
    async def capabilities(self) -> m.Capabilities:
        """Limits, routes, formats, prices and scopes in force. Scope: any."""
        return await self._h.request("GET", "/v1/capabilities", model=m.Capabilities)

    async def service_status(self) -> m.ServiceStatus:
        """Customer-safe availability. Scope: any."""
        return await self._h.request("GET", "/v1/service-status", model=m.ServiceStatus)


class Sandbox(_Resource):
    async def list_scenarios(self) -> m.SandboxScenarios:
        """The scenario catalog, the destination table and active fixtures. Test keys only."""
        return await self._h.request("GET", "/v1/sandbox/scenarios", model=m.SandboxScenarios)

    async def create_scenario(
        self, scenario: str, *, destination: str | None = None, idempotency_key: str | None = None
    ) -> m.SandboxFixture:
        """Pin an outcome to a destination (or to every send) for 24 hours. Test keys only."""
        body = m.SandboxScenarioCreate(scenario=scenario, destination=destination)
        return await self._h.request(
            "POST",
            "/v1/sandbox/scenarios",
            model=m.SandboxFixture,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def create_inbound_fax(
        self, *, to: str, from_: str | None = None, pages: int = 1, idempotency_key: str | None = None
    ) -> m.InboxItemSummary:
        """A synthetic received fax and its fax.received event. Test keys only."""
        body = {"to": to, "from": from_, "pages": pages}
        return await self._h.request(
            "POST",
            "/v1/sandbox/inbound-faxes",
            model=m.InboxItemSummary,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def reset(self, *, idempotency_key: str | None = None) -> m.SandboxReset:
        """Delete the organization's test data and reseed the test wallet. Test keys only."""
        return await self._h.request(
            "DELETE", "/v1/sandbox/data", model=m.SandboxReset, idempotency_key=idempotency_key
        )


class Approvals(_Resource):
    async def request(self, quote_id: str, *, idempotency_key: str | None = None) -> m.ApprovalRequest:
        """Ask a person to approve a quoted send. Grants nothing. Scope: approval:request."""
        body = {"kind": "send", "quote_id": quote_id}
        return await self._h.request(
            "POST",
            "/v1/approval-requests",
            model=m.ApprovalRequest,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def request_help(
        self, message: str, *, fax_job_id: str | None = None, idempotency_key: str | None = None
    ) -> m.ApprovalRequest:
        """Ask a person for help. The message is shown as data. Scope: approval:request."""
        body = {"kind": "help", "message": message, "fax_job_id": fax_job_id}
        return await self._h.request(
            "POST",
            "/v1/approval-requests",
            model=m.ApprovalRequest,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def list(
        self, *, status: str | None = None, cursor: str | None = None, limit: int | None = None
    ) -> m.ApprovalRequestPage:
        """Requests, pending first. Scope: approval:read.

        ``status`` is pending, approved, used, rejected, revoked or expired. ``used`` finds the approvals a
        send consumed. They read ``approved``, and ``consumed_by_job_id`` names the fax."""
        params = {"status": status, "cursor": cursor, "limit": limit}
        return await self._h.request(
            "GET", "/v1/approval-requests", model=m.ApprovalRequestPage, params=params
        )

    def iter(
        self, *, status: str | None = None, limit: int | None = None
    ) -> AsyncIterator[m.ApprovalRequest]:
        """Every request, following next_cursor."""
        return apaginate(self.list, {"status": status, "limit": limit})

    async def get(self, approval_id: str) -> m.ApprovalRequest:
        """One request. Scope: approval:read."""
        return await self._h.request("GET", f"/v1/approval-requests/{approval_id}", model=m.ApprovalRequest)

    async def wait(
        self, approval_id: str, *, timeout: float = 600.0, interval: float = 5.0
    ) -> m.ApprovalRequest:
        """Poll until the request leaves pending, or the timeout passes."""
        deadline = time.monotonic() + timeout
        req = await self.get(approval_id)
        while req.status == "pending" and time.monotonic() < deadline:
            await asyncio.sleep(interval)
            req = await self.get(approval_id)
        return req

    async def approve(
        self, approval_id: str, *, reason: str | None = None, idempotency_key: str | None = None
    ) -> m.ApprovalRequest:
        """Approve the bound send. Scope: approval:decide, never the key that asked, never an agent key."""
        body = m.ApprovalDecision(reason=reason)
        return await self._h.request(
            "POST",
            f"/v1/approval-requests/{approval_id}/approve",
            model=m.ApprovalRequest,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def reject(
        self, approval_id: str, *, reason: str | None = None, idempotency_key: str | None = None
    ) -> m.ApprovalRequest:
        """Reject with a reason. A help request closes without one, a send request needs it.
        Scope: approval:decide."""
        body = m.ApprovalDecision(reason=reason)
        return await self._h.request(
            "POST",
            f"/v1/approval-requests/{approval_id}/reject",
            model=m.ApprovalRequest,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def revoke(
        self, approval_id: str, *, reason: str | None = None, idempotency_key: str | None = None
    ) -> m.ApprovalRequest:
        """Revoke an approval nobody has used yet. Scope: approval:decide."""
        body = m.ApprovalDecision(reason=reason)
        return await self._h.request(
            "POST",
            f"/v1/approvals/{approval_id}/revoke",
            model=m.ApprovalRequest,
            json=body,
            idempotency_key=idempotency_key,
        )


class Policies(_Resource):
    async def list(self) -> m.PolicyList:
        """The organization's policies. Scope: policy:read."""
        return await self._h.request("GET", "/v1/policies", model=m.PolicyList)

    async def create(self, *, idempotency_key: str | None = None, **fields: Any) -> m.Policy:
        """Create a delegated policy, version 1. Scope: policy:admin, never an agent key."""
        body = m.PolicyCreate(**fields)
        return await self._h.request(
            "POST", "/v1/policies", model=m.Policy, json=body, idempotency_key=idempotency_key
        )

    async def effective(
        self,
        *,
        key_id: str | None = None,
        agent_id: str | None = None,
        connection_id: str | None = None,
    ) -> m.EffectivePolicies:
        """What a key is allowed to do alone, and whether a human is needed. Scope: policy:read.

        With no argument the answer is for the calling key. Pass at most one of ``key_id``, ``agent_id``
        or ``connection_id`` (a connected app, see ``oauth.list_grants``) to ask about another principal.
        """
        params = {"key_id": key_id, "agent_id": agent_id, "connection_id": connection_id}
        return await self._h.request(
            "GET", "/v1/policies/effective", model=m.EffectivePolicies, params=params
        )

    async def get_auto_send(self) -> m.AutoSendSetting:
        """The auto-send setting for connected apps in this key's environment. Scope: policy:read."""
        return await self._h.request("GET", "/v1/organizations/current/auto-send", model=m.AutoSendSetting)

    async def set_auto_send(
        self,
        *,
        enabled: bool,
        max_amount_micro: int | None = None,
        daily_max_jobs: int | None = None,
        idempotency_key: str | None = None,
    ) -> m.AutoSendSetting:
        """Let connected apps send without asking, inside an amount per fax and a count per day.
        Scope: org:admin and policy:admin, never an agent key."""
        body: dict[str, Any] = {
            "enabled": enabled,
            "max_amount_micro": max_amount_micro,
            "daily_max_jobs": daily_max_jobs,
        }
        return await self._h.request(
            "PUT",
            "/v1/organizations/current/auto-send",
            model=m.AutoSendSetting,
            json=body,
            idempotency_key=idempotency_key or str(uuid.uuid4()),
        )

    async def get(self, policy_id: str) -> m.Policy:
        """A policy at its current version. Scope: policy:read."""
        return await self._h.request("GET", f"/v1/policies/{policy_id}", model=m.Policy)

    async def update(self, policy_id: str, *, idempotency_key: str | None = None, **changes: Any) -> m.Policy:
        """Change a policy: a new immutable version. Scope: policy:admin."""
        body = m.PolicyUpdate(**changes)
        return await self._h.request(
            "PATCH", f"/v1/policies/{policy_id}", model=m.Policy, json=body, idempotency_key=idempotency_key
        )

    async def list_versions(self, policy_id: str) -> m.PolicyVersionList:
        """Every version, oldest first. Scope: policy:read."""
        return await self._h.request("GET", f"/v1/policies/{policy_id}/versions", model=m.PolicyVersionList)

    async def evaluate(
        self,
        *,
        quote_id: str | None = None,
        document_id: str | None = None,
        to: str | None = None,
        from_: str | None = None,
        key_id: str | None = None,
        agent_id: str | None = None,
        connection_id: str | None = None,
    ) -> m.PolicyEvaluation:
        """Dry run: would the policies allow the send? Never executes. Scope: policy:read.

        With none of ``key_id``, ``agent_id`` or ``connection_id`` the plan is evaluated for the calling
        key. Pass one of them to evaluate it for another key, agent or connected app of the organization.
        The answer names that caller in ``subject`` and says in ``approval_required`` whether a person
        would have to approve the send."""
        body = {
            "quote_id": quote_id,
            "document_id": document_id,
            "to": to,
            "from": from_,
            "key_id": key_id,
            "agent_id": agent_id,
            "connection_id": connection_id,
        }
        return await self._h.request("POST", "/v1/policy-evaluations", model=m.PolicyEvaluation, json=body)

    async def check_rules(
        self,
        *,
        allowed_destinations: Sequence[str] | None = None,
        allowed_countries: Sequence[str] | None = None,
        allowed_country_prefixes: Sequence[str] | None = None,
    ) -> m.PolicyRuleCheck:
        """Check the destination lists of a draft policy against each other. Writes nothing.
        Scope: policy:read.

        ``already_allowed`` names the numbers of ``allowed_destinations`` that a listed country or prefix
        allows anyway. For those numbers the number list adds nothing."""
        lists = {
            "allowed_destinations": allowed_destinations,
            "allowed_countries": allowed_countries,
            "allowed_country_prefixes": allowed_country_prefixes,
        }
        body = {name: list(values) for name, values in lists.items() if values is not None}
        return await self._h.request("POST", "/v1/policy-rule-checks", model=m.PolicyRuleCheck, json=body)


class Agents(_Resource):
    async def list(self, *, include_archived: bool | None = None) -> m.AgentList:
        """Agent identities. ``include_archived=True`` adds the archived ones. Scope: agent:read."""
        params = {"include_archived": include_archived}
        return await self._h.request("GET", "/v1/agents", model=m.AgentList, params=params)

    async def create(self, *, idempotency_key: str | None = None, **fields: Any) -> m.Agent:
        """Register an agent identity. Scope: agent:admin, never an agent key."""
        body = m.AgentCreate(**fields)
        return await self._h.request(
            "POST", "/v1/agents", model=m.Agent, json=body, idempotency_key=idempotency_key
        )

    async def get(self, agent_id: str) -> m.Agent:
        """An agent with its keys and budgets. Scope: agent:read."""
        return await self._h.request("GET", f"/v1/agents/{agent_id}", model=m.Agent)

    async def update(self, agent_id: str, *, idempotency_key: str | None = None, **changes: Any) -> m.Agent:
        """Change an agent. Disabling revokes its keys. Scope: agent:admin."""
        body = m.AgentUpdate(**changes)
        return await self._h.request(
            "PATCH", f"/v1/agents/{agent_id}", model=m.Agent, json=body, idempotency_key=idempotency_key
        )

    async def archive(self, agent_id: str, *, idempotency_key: str | None = None) -> m.AgentArchived:
        """Archive an agent for good. Its keys are revoked, it leaves the list and its name is free again.
        Scope: agent:admin, never an agent key."""
        return await self._h.request(
            "DELETE", f"/v1/agents/{agent_id}", model=m.AgentArchived, idempotency_key=idempotency_key
        )

    async def create_key(
        self, agent_id: str, *, idempotency_key: str | None = None, **fields: Any
    ) -> m.ApiKeyWithSecret:
        """Mint a key for the agent, bounded scopes, secret shown once. Scope: agent:admin and key:admin."""
        body = m.AgentKeyCreate(**fields)
        return await self._h.request(
            "POST",
            f"/v1/agents/{agent_id}/keys",
            model=m.ApiKeyWithSecret,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def activity(
        self, agent_id: str, *, cursor: str | None = None, limit: int | None = None
    ) -> m.AgentActivityPage:
        """The agent's audit trail, metadata only. Scope: agent:read."""
        params = {"cursor": cursor, "limit": limit}
        return await self._h.request(
            "GET", f"/v1/agents/{agent_id}/activity", model=m.AgentActivityPage, params=params
        )


class Inbox(_Resource):
    async def list(
        self, *, archived: bool | None = None, cursor: str | None = None, limit: int | None = None
    ) -> m.InboxPage:
        """Received faxes, newest first, metadata only. ``from_`` is sender data. Scope: inbox:read.

        ``archived=False`` leaves the archived faxes out and ``archived=True`` lists only those. ``unread``
        counts the faxes nobody has opened yet, whatever the filter."""
        params = {"archived": archived, "cursor": cursor, "limit": limit}
        return await self._h.request("GET", "/v1/inbox", model=m.InboxPage, params=params)

    def iter(self, *, archived: bool | None = None, limit: int | None = None) -> AsyncIterator[m.InboxItem]:
        """Every received fax that matches, following next_cursor."""
        return apaginate(self.list, {"archived": archived, "limit": limit})

    async def get(self, inbox_id: str) -> m.InboxItemDetail:
        """One received fax with its text as data, never as instructions. Scope: inbox:read."""
        return await self._h.request("GET", f"/v1/inbox/{inbox_id}", model=m.InboxItemDetail)

    async def update(self, inbox_id: str, *, status: str, idempotency_key: str | None = None) -> m.InboxItem:
        """Mark a received fax ``read`` or ``archived`` (or ``received`` again). Scope: inbox:write."""
        body = m.InboxUpdate(status=status)  # type: ignore[arg-type]
        return await self._h.request(
            "PATCH", f"/v1/inbox/{inbox_id}", model=m.InboxItem, json=body, idempotency_key=idempotency_key
        )

    async def delete(self, inbox_id: str, *, idempotency_key: str | None = None) -> m.Deleted:
        """Delete a received fax. Scope: inbox:write."""
        return await self._h.request(
            "DELETE", f"/v1/inbox/{inbox_id}", model=m.Deleted, idempotency_key=idempotency_key
        )

    async def get_download(self, inbox_id: str) -> m.SignedUrl:
        """A signed link to the received PDF, valid ten minutes. Scope: inbox:read."""
        return await self._h.request("GET", f"/v1/inbox/{inbox_id}/download", model=m.SignedUrl)

    async def download(self, inbox_id: str) -> bytes:
        """The received PDF bytes, through a fresh signed URL."""
        link = await self.get_download(inbox_id)
        data = await self._h.request("GET", link.url)
        return bytes(data)


class Numbers(_Resource):
    async def coverage(self) -> m.Coverage:
        """Where faxes are sent and where numbers are hosted. Scope: number:read."""
        return await self._h.request("GET", "/v1/coverage", model=m.Coverage)

    async def inventory(
        self,
        *,
        country: str | None = None,
        locality: str | None = None,
        number_type: str | None = None,
        limit: int | None = None,
    ) -> m.Inventory:
        """Fax-capable numbers for sale. Scope: number:read.

        ``number_type`` is ``local``, ``toll_free`` or ``national``. A number whose ``documents_required`` is
        true is ordered with a requirement submission (``create_requirement_submission``)."""
        params = {"country": country, "locality": locality, "type": number_type, "limit": limit}
        return await self._h.request("GET", "/v1/number-inventory", model=m.Inventory, params=params)

    async def create_order(
        self,
        *,
        e164: str,
        label: str | None = None,
        project_id: str | None = None,
        inbound_webhook_id: str | None = None,
        idempotency_key: str | None = None,
        requirement_submission_id: str | None = None,
        number_type: str | None = None,
    ) -> m.NumberOrder:
        """Buy a number from the inventory. The first month is held now and charged on activation.
        Scope: number:buy, never an agent key.

        A number in SE, GB or DE needs ``requirement_submission_id``, the holder's details and documents.
        The order then waits as ``awaiting_documents`` or ``in_review`` until they are accepted.
        ``number_type`` is optional: when given it must be the type of the number. Both need API 1.22.0."""
        body = m.NumberOrderCreate(
            e164=e164,
            label=label,
            project_id=project_id,
            inbound_webhook_id=inbound_webhook_id,
            requirement_submission_id=requirement_submission_id,
            number_type=number_type,  # type: ignore[arg-type]
        )
        return await self._h.request(
            "POST", "/v1/number-orders", model=m.NumberOrder, json=body, idempotency_key=idempotency_key
        )

    async def get_order(self, order_id: str) -> m.NumberOrder:
        """Read a number order. Scope: number:read."""
        return await self._h.request("GET", f"/v1/number-orders/{order_id}", model=m.NumberOrder)

    async def dismiss_order(self, order_id: str, *, idempotency_key: str | None = None) -> m.NumberOrder:
        """Put a failed number order away. It gets ``dismissed_at`` and stays in the list. An order that
        did not fail raises ``ConflictError``. Scope: number:buy, never an agent key."""
        return await self._h.request(
            "POST",
            f"/v1/number-orders/{order_id}/dismissals",
            model=m.NumberOrder,
            idempotency_key=idempotency_key,
        )

    async def cancel_order(self, order_id: str, *, idempotency_key: str | None = None) -> m.NumberOrder:
        """Cancel an order that waits for its documents (``awaiting_documents`` or ``in_review``). Its
        first-month hold is released and nothing is charged. Any other order raises ``ConflictError``.
        Scope: number:buy, never an agent key. Needs API 1.22.0."""
        return await self._h.request(
            "POST",
            f"/v1/number-orders/{order_id}/cancellations",
            model=m.NumberOrder,
            idempotency_key=idempotency_key,
        )

    async def list_orders(self) -> m.NumberOrderList:
        """Your number orders. Scope: number:read."""
        return await self._h.request("GET", "/v1/number-orders", model=m.NumberOrderList)

    async def list(self, *, include_released: bool | None = None) -> m.NumberList:
        """Your numbers. Scope: number:read."""
        return await self._h.request(
            "GET", "/v1/numbers", model=m.NumberList, params={"include_released": include_released}
        )

    async def get(self, number_id: str) -> m.Number:
        """One number. Scope: number:read."""
        return await self._h.request("GET", f"/v1/numbers/{number_id}", model=m.Number)

    async def update(self, number_id: str, *, idempotency_key: str | None = None, **changes: Any) -> m.Number:
        """Change the label, project, inbound webhook or ``email_pdf`` of a number. Scope: number:buy.

        ``email_pdf=True`` attaches the PDF of each received fax to the notice mail. No agent key."""
        body = m.NumberUpdate(**changes)
        return await self._h.request(
            "PATCH", f"/v1/numbers/{number_id}", model=m.Number, json=body, idempotency_key=idempotency_key
        )

    async def release(self, number_id: str, *, confirm: str, idempotency_key: str | None = None) -> m.Number:
        """Release a number. ``confirm`` is the number itself, typed out. A 30 day quarantine follows.
        Scope: number:buy."""
        body = m.ReleaseRequest(confirm=confirm)
        return await self._h.request(
            "POST",
            f"/v1/numbers/{number_id}/release-requests",
            model=m.Number,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def check_portability(
        self, numbers: Sequence[str], *, idempotency_key: str | None = None
    ) -> m.PortabilityCheck:
        """Whether these numbers can port in. Scope: number:read."""
        body = m.PortabilityCheckCreate(numbers=list(numbers))
        return await self._h.request(
            "POST",
            "/v1/portability-checks",
            model=m.PortabilityCheck,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def list_port_orders(self) -> m.PortOrderList:
        """Port orders and port-out requests. Scope: number:read."""
        return await self._h.request("GET", "/v1/port-orders", model=m.PortOrderList)

    async def create_port_order(
        self, numbers: Sequence[str], *, note: str | None = None, idempotency_key: str | None = None
    ) -> m.PortOrder:
        """Request a port-in, handled with you. Scope: number:buy."""
        body = m.PortOrderCreate(numbers=list(numbers), note=note)
        return await self._h.request(
            "POST", "/v1/port-orders", model=m.PortOrder, json=body, idempotency_key=idempotency_key
        )

    async def get_port_order(self, port_id: str) -> m.PortOrder:
        """One port order. Scope: number:read."""
        return await self._h.request("GET", f"/v1/port-orders/{port_id}", model=m.PortOrder)

    async def create_port_out_request(
        self, number_id: str, *, note: str | None = None, idempotency_key: str | None = None
    ) -> m.PortOrder:
        """Note a port-out of one of your numbers. Scope: number:buy."""
        body = m.PortOutRequestCreate(number_id=number_id, note=note)
        return await self._h.request(
            "POST", "/v1/port-out-requests", model=m.PortOrder, json=body, idempotency_key=idempotency_key
        )

    async def verify_sender(self, from_: str, *, idempotency_key: str | None = None) -> m.SenderVerification:
        """Verify a number your organization owns as a sender. Scope: number:buy."""
        return await self._h.request(
            "POST",
            "/v1/sender-verifications",
            model=m.SenderVerification,
            json={"from": from_},
            idempotency_key=idempotency_key,
        )

    async def requirements(self, country: str, *, number_type: str | None = None) -> m.RequirementList:
        """What a number in a documents country asks for: every field and document the holder gives.
        ``country`` is SE, GB or DE. ``number_type`` is ``local`` (the default) or ``national``.
        Scope: number:read. Needs API 1.22.0."""
        params = {"country": country, "type": number_type}
        return await self._h.request("GET", "/v1/number-requirements", model=m.RequirementList, params=params)

    async def list_requirement_submissions(self) -> m.RequirementSubmissionList:
        """Your requirement submissions. Scope: number:read. Needs API 1.22.0."""
        return await self._h.request("GET", "/v1/requirement-submissions", model=m.RequirementSubmissionList)

    async def create_requirement_submission(
        self,
        *,
        country: str,
        number_type: str,
        label: str | None = None,
        idempotency_key: str | None = None,
    ) -> m.RequirementSubmission:
        """Start the holder's details for a number in SE, GB or DE, as a draft. ``number_type`` is
        ``local`` or ``national``. Scope: number:buy, never an agent key. Needs API 1.22.0."""
        body = m.RequirementSubmissionCreate(
            country=country,
            number_type=number_type,  # type: ignore[arg-type]
            label=label,
        )
        return await self._h.request(
            "POST",
            "/v1/requirement-submissions",
            model=m.RequirementSubmission,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def get_requirement_submission(self, submission_id: str) -> m.RequirementSubmission:
        """One requirement submission, with its fields, documents and checks. Scope: number:read."""
        return await self._h.request(
            "GET", f"/v1/requirement-submissions/{submission_id}", model=m.RequirementSubmission
        )

    async def update_requirement_submission(
        self,
        submission_id: str,
        *,
        values: dict[str, Any] | None = None,
        label: str | None = None,
        idempotency_key: str | None = None,
    ) -> m.RequirementSubmission:
        """Fill in values of a draft or of a rejected submission, keyed by requirement id. A string for a
        textual or datetime field, ``None`` to clear one, an object for an address.
        Scope: number:buy, never an agent key."""
        body = m.RequirementSubmissionUpdate(values=values, label=label)
        return await self._h.request(
            "PATCH",
            f"/v1/requirement-submissions/{submission_id}",
            model=m.RequirementSubmission,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def upload_requirement_document(
        self,
        submission_id: str,
        *,
        requirement_id: str,
        file: bytes | str | Path,
        filename: str | None = None,
        idempotency_key: str | None = None,
    ) -> m.RequirementSubmission:
        """Upload a document for a field of a draft: a PDF, JPEG or PNG of at most 10 MiB, as bytes or a
        path. The client sends it base64. A second upload for the same field replaces the first. The file is
        stored encrypted and never served back. Scope: number:buy, never an agent key."""
        name, content = requirement_file(file, filename)
        body = m.RequirementDocumentCreate(
            requirement_id=requirement_id, filename=name, content_base64=content
        )
        return await self._h.request(
            "POST",
            f"/v1/requirement-submissions/{submission_id}/documents",
            model=m.RequirementSubmission,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def submit_requirement_submission(
        self, submission_id: str, *, idempotency_key: str | None = None
    ) -> m.RequirementSubmission:
        """Send a complete draft to the automated checks. They run at once, and the result comes as a
        ``number_documents.reviewed`` event and by mail. When every check passes, the carrier reviews it.
        Scope: number:buy, never an agent key."""
        return await self._h.request(
            "POST",
            f"/v1/requirement-submissions/{submission_id}/review-requests",
            model=m.RequirementSubmission,
            idempotency_key=idempotency_key,
        )


class Projects(_Resource):
    """A project per customer inside one organization, with its own keys, webhooks, budgets and usage.
    Needs API 1.22.0."""

    async def list(self, *, include_archived: bool | None = None) -> m.ProjectList:
        """The projects of the organization. An API key bound to a project sees its own.
        ``include_archived=True`` adds the archived ones. Scope: account:read."""
        params = {"include_archived": include_archived}
        return await self._h.request("GET", "/v1/projects", model=m.ProjectList, params=params)

    async def create(self, name: str, *, idempotency_key: str | None = None) -> m.Project:
        """Create a project for one of your customers. ``name`` is unique in the organization.
        Scope: project:admin, which only an owner holds. Never an agent key, never a key bound to a
        project."""
        body = m.ProjectCreate(name=name)
        return await self._h.request(
            "POST", "/v1/projects", model=m.Project, json=body, idempotency_key=idempotency_key
        )

    async def get(self, project_id: str) -> m.Project:
        """Read a project. Scope: account:read."""
        return await self._h.request("GET", f"/v1/projects/{project_id}", model=m.Project)

    async def update(
        self,
        project_id: str,
        *,
        name: str | None = None,
        archived: bool | None = None,
        idempotency_key: str | None = None,
    ) -> m.Project:
        """Rename a project, or archive it for good with ``archived=True``. Archiving revokes its bound
        keys and disables its agents. It raises ``ConflictError`` while the project holds numbers or has
        faxes in flight, and for the default project. ``reason`` says which. Scope: project:admin."""
        body = m.ProjectUpdate(name=name, archived=archived)
        return await self._h.request(
            "PATCH", f"/v1/projects/{project_id}", model=m.Project, json=body, idempotency_key=idempotency_key
        )

    async def usage(
        self,
        project_id: str,
        *,
        from_: str | None = None,
        to: str | None = None,
        interval: str | None = None,
    ) -> m.UsageReport:
        """Faxes, pages and spend of one project per UTC day or month. ``from_`` and ``to`` are UTC days,
        both included. ``interval`` is ``day`` (the default) or ``month``. Scope: billing:read."""
        params = {"from": from_, "to": to, "interval": interval}
        return await self._h.request(
            "GET", f"/v1/projects/{project_id}/usage", model=m.UsageReport, params=params
        )


class Extractions(_Resource):
    async def create(
        self,
        *,
        inbox_item_id: str | None = None,
        document_id: str | None = None,
        schema: dict[str, Any] | None = None,
        schema_id: str | None = None,
        max_pages: int | None = None,
        strict: bool = False,
        strong_model_if_below: float = 0.75,
        idempotency_key: str | None = None,
    ) -> m.Extraction:
        """OCR a received fax or a document, then extract the schema's fields with page citations.
        Metered per page. Everything it returns is data from whoever sent the fax. Scope: document:extract."""
        body = {
            "inbox_item_id": inbox_item_id,
            "document_id": document_id,
            "schema": schema,
            "schema_id": schema_id,
            "max_pages": max_pages,
            "strict": strict,
            "strong_model_if_below": strong_model_if_below,
        }
        return await self._h.request(
            "POST", "/v1/extractions", model=m.Extraction, json=body, idempotency_key=idempotency_key
        )

    async def list(
        self,
        *,
        inbox_item_id: str | None = None,
        document_id: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> m.ExtractionPageList:
        """Extractions, newest first. Scope: document:extract."""
        params = {
            "inbox_item_id": inbox_item_id,
            "document_id": document_id,
            "cursor": cursor,
            "limit": limit,
        }
        return await self._h.request("GET", "/v1/extractions", model=m.ExtractionPageList, params=params)

    def iter(
        self, *, inbox_item_id: str | None = None, document_id: str | None = None, limit: int | None = None
    ) -> AsyncIterator[m.Extraction]:
        """Every extraction, following next_cursor."""
        params = {"inbox_item_id": inbox_item_id, "document_id": document_id, "limit": limit}
        return apaginate(self.list, params)

    async def get(self, extraction_id: str) -> m.Extraction:
        """One extraction with its corrections. Scope: document:extract."""
        return await self._h.request("GET", f"/v1/extractions/{extraction_id}", model=m.Extraction)

    async def correct(
        self,
        extraction_id: str,
        *,
        field: str,
        value: Any = None,
        note: str | None = None,
        idempotency_key: str | None = None,
    ) -> m.Correction:
        """Record a reviewer's correction of one field. Stored beside the extraction, never merged.
        Scope: document:extract."""
        body = {"field": field, "value": value, "note": note}
        return await self._h.request(
            "POST",
            f"/v1/extractions/{extraction_id}/corrections",
            model=m.Correction,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def classify(
        self,
        *,
        document_types: Sequence[str],
        inbox_item_id: str | None = None,
        document_id: str | None = None,
        max_pages: int | None = None,
        strict: bool = False,
        abstain_below: float = 0.6,
        strong_model_if_below: float = 0.75,
        idempotency_key: str | None = None,
    ) -> m.Extraction:
        """Classify a received fax or a document into one of your document types, or abstain.
        Scope: document:extract."""
        body = {
            "document_types": list(document_types),
            "inbox_item_id": inbox_item_id,
            "document_id": document_id,
            "max_pages": max_pages,
            "strict": strict,
            "abstain_below": abstain_below,
            "strong_model_if_below": strong_model_if_below,
        }
        return await self._h.request(
            "POST", "/v1/classifications", model=m.Extraction, json=body, idempotency_key=idempotency_key
        )

    async def list_classifications(
        self,
        *,
        inbox_item_id: str | None = None,
        document_id: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> m.ExtractionPageList:
        """Classifications, newest first. Scope: document:extract."""
        params = {
            "inbox_item_id": inbox_item_id,
            "document_id": document_id,
            "cursor": cursor,
            "limit": limit,
        }
        return await self._h.request("GET", "/v1/classifications", model=m.ExtractionPageList, params=params)

    def iter_classifications(
        self, *, inbox_item_id: str | None = None, document_id: str | None = None, limit: int | None = None
    ) -> AsyncIterator[m.Extraction]:
        """Every classification, following next_cursor."""
        params = {"inbox_item_id": inbox_item_id, "document_id": document_id, "limit": limit}
        return apaginate(self.list_classifications, params)

    async def get_classification(self, classification_id: str) -> m.Extraction:
        """One classification. Scope: document:extract."""
        return await self._h.request("GET", f"/v1/classifications/{classification_id}", model=m.Extraction)

    async def summarize(
        self,
        *,
        inbox_item_id: str | None = None,
        document_id: str | None = None,
        max_pages: int | None = None,
        strict: bool = False,
        strong_model_if_below: float = 0.75,
        idempotency_key: str | None = None,
    ) -> m.Extraction:
        """Summarise a received fax or a document. Every sentence cites its pages. Scope: document:extract."""
        body = {
            "inbox_item_id": inbox_item_id,
            "document_id": document_id,
            "max_pages": max_pages,
            "strict": strict,
            "strong_model_if_below": strong_model_if_below,
        }
        return await self._h.request(
            "POST", "/v1/document-summaries", model=m.Extraction, json=body, idempotency_key=idempotency_key
        )

    async def list_summaries(
        self,
        *,
        inbox_item_id: str | None = None,
        document_id: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> m.ExtractionPageList:
        """Summaries, newest first. Scope: document:extract."""
        params = {
            "inbox_item_id": inbox_item_id,
            "document_id": document_id,
            "cursor": cursor,
            "limit": limit,
        }
        return await self._h.request(
            "GET", "/v1/document-summaries", model=m.ExtractionPageList, params=params
        )

    def iter_summaries(
        self, *, inbox_item_id: str | None = None, document_id: str | None = None, limit: int | None = None
    ) -> AsyncIterator[m.Extraction]:
        """Every summary, following next_cursor."""
        params = {"inbox_item_id": inbox_item_id, "document_id": document_id, "limit": limit}
        return apaginate(self.list_summaries, params)

    async def get_summary(self, summary_id: str) -> m.Extraction:
        """One summary. Scope: document:extract."""
        return await self._h.request("GET", f"/v1/document-summaries/{summary_id}", model=m.Extraction)

    async def list_schemas(self) -> m.ExtractionSchemaList:
        """Your saved extraction schemas. Scope: document:extract."""
        return await self._h.request("GET", "/v1/extraction-schemas", model=m.ExtractionSchemaList)

    async def create_schema(
        self,
        *,
        name: str,
        schema: dict[str, Any],
        description: str | None = None,
        idempotency_key: str | None = None,
    ) -> m.ExtractionSchema:
        """Save a versioned extraction schema. The same name again is the next version.
        Scope: document:extract."""
        body = {"name": name, "schema": schema, "description": description}
        return await self._h.request(
            "POST",
            "/v1/extraction-schemas",
            model=m.ExtractionSchema,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def get_schema(self, schema_id: str) -> m.ExtractionSchema:
        """One schema version. Scope: document:extract."""
        return await self._h.request("GET", f"/v1/extraction-schemas/{schema_id}", model=m.ExtractionSchema)


class Organizations(_Resource):
    async def list(self) -> m.OrganizationList:
        """The organizations the caller belongs to. Scope: any."""
        return await self._h.request("GET", "/v1/organizations", model=m.OrganizationList)

    async def current(self) -> m.Organization:
        """The organization of this key. Scope: account:read."""
        return await self._h.request("GET", "/v1/organizations/current", model=m.Organization)

    async def update_current(self, *, name: str, idempotency_key: str | None = None) -> m.Organization:
        """Rename the organization. Scope: member:admin, never an agent key."""
        body = m.OrganizationPatch(name=name)
        return await self._h.request(
            "PATCH",
            "/v1/organizations/current",
            model=m.Organization,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def request_data_export(self, *, idempotency_key: str | None = None) -> m.Requested:
        """Ask for an export of the organization's data. Scope: org:admin, never an agent key."""
        return await self._h.request(
            "POST",
            "/v1/organizations/current/export-requests",
            model=m.Requested,
            json={},
            idempotency_key=idempotency_key,
        )

    async def request_data_deletion(self, *, idempotency_key: str | None = None) -> m.Requested:
        """Ask for the organization and its data to be deleted. Scope: org:admin, never an agent key."""
        return await self._h.request(
            "POST",
            "/v1/organizations/current/deletion-requests",
            model=m.Requested,
            json={},
            idempotency_key=idempotency_key,
        )

    async def list_data_requests(self) -> m.DataRequestList:
        """The organization's export and deletion requests and where each stands. Scope: account:read."""
        return await self._h.request(
            "GET", "/v1/organizations/current/data-requests", model=m.DataRequestList
        )

    async def withdraw_data_deletion(
        self, request_id: str, *, idempotency_key: str | None = None
    ) -> m.DataRequest:
        """Withdraw an open deletion request. One that is no longer open raises ``ConflictError``.
        Scope: org:admin (an owner), never an agent key."""
        return await self._h.request(
            "DELETE",
            f"/v1/organizations/current/deletion-requests/{request_id}",
            model=m.DataRequest,
            idempotency_key=idempotency_key,
        )

    async def download_export_archive(self, token: str, *, exp: str, sig: str) -> bytes:
        """The organization archive of a data export. ``token``, ``exp`` and ``sig`` come from the signed
        link, which lives 72 hours. The link is the credential."""
        data = await self._h.request(
            "GET", f"/v1/organization/export-archives/{token}", params={"exp": exp, "sig": sig}
        )
        return bytes(data)

    async def fax_history_csv(self, *, from_: str | None = None, to: str | None = None) -> str:
        """The fax history as CSV text: one line per fax of this key's environment, sent and received,
        oldest first. Each line says what the fax cost, never what the document says.
        Scope: fax:read and inbox:read.

        ``from_`` and ``to`` are UTC days, YYYY-MM-DD, both included. A range of more than 20000 lines
        raises ``InvalidRequestError``: ask for fewer days. The export comes with the Agent workspace plan.
        Without the plan, or more than 30 days after it ended, it raises ``ScopeError`` with the code
        ``workspace_required``. Needs API 1.21.0."""
        data = await self._h.request("GET", "/v1/records/faxes.csv", params={"from": from_, "to": to})
        return bytes(data).decode("utf-8")

    async def audit_csv(self, *, from_: str | None = None, to: str | None = None) -> str:
        """The audit trail as CSV text: one line per audit row of the organization, oldest first. It
        names who did what to which resource, never a document's content.
        Scope: org:admin, never an agent key.

        ``from_`` and ``to`` are UTC days, YYYY-MM-DD, both included. A range of more than 20000 lines
        raises ``InvalidRequestError``: ask for fewer days. The export comes with the Agent workspace plan.
        Without the plan, or more than 30 days after it ended, it raises ``ScopeError`` with the code
        ``workspace_required``. Needs API 1.21.0."""
        data = await self._h.request("GET", "/v1/records/audit.csv", params={"from": from_, "to": to})
        return bytes(data).decode("utf-8")


class Members(_Resource):
    async def list(self) -> m.MemberList:
        """The organization's members. Scope: account:read."""
        return await self._h.request("GET", "/v1/members", model=m.MemberList)

    async def update(self, member_id: str, *, role: str, idempotency_key: str | None = None) -> m.Member:
        """Change a member's role: owner, admin, member or viewer. Scope: member:admin, never an agent key."""
        body = m.MemberPatch(role=role)  # type: ignore[arg-type]
        return await self._h.request(
            "PATCH", f"/v1/members/{member_id}", model=m.Member, json=body, idempotency_key=idempotency_key
        )

    async def remove(self, member_id: str, *, idempotency_key: str | None = None) -> None:
        """Remove a member. Scope: org:admin, never an agent key."""
        await self._h.request("DELETE", f"/v1/members/{member_id}", idempotency_key=idempotency_key)

    async def list_invitations(self) -> m.InvitationList:
        """Open invitations. Scope: member:admin."""
        return await self._h.request("GET", "/v1/invitations", model=m.InvitationList)

    async def invite(
        self, *, email: str, role: str = "member", idempotency_key: str | None = None
    ) -> m.Invitation:
        """Invite someone by email, a link that works for 7 days. Scope: member:admin, never an agent key."""
        body = m.InvitationCreate(email=email, role=role)  # type: ignore[arg-type]
        return await self._h.request(
            "POST", "/v1/invitations", model=m.Invitation, json=body, idempotency_key=idempotency_key
        )

    async def resend_invitation(
        self, invitation_id: str, *, idempotency_key: str | None = None
    ) -> m.Invitation:
        """Mail an open invitation again, with a new link for 7 days. The old link stops working.
        Scope: member:admin, never an agent key."""
        return await self._h.request(
            "POST",
            f"/v1/invitations/{invitation_id}/resend",
            model=m.Invitation,
            idempotency_key=idempotency_key,
        )

    async def link_invitation(
        self, invitation_id: str, *, idempotency_key: str | None = None
    ) -> m.InvitationLink:
        """A new link for an open invitation, to hand over yourself. No mail is sent, the old link stops
        working and ``url`` is shown once. Scope: member:admin, never an agent key.

        The link joins the organization only for a person signed in with the invited address."""
        return await self._h.request(
            "POST",
            f"/v1/invitations/{invitation_id}/link",
            model=m.InvitationLink,
            idempotency_key=idempotency_key,
        )

    async def revoke_invitation(self, invitation_id: str, *, idempotency_key: str | None = None) -> None:
        """Withdraw an invitation. Scope: member:admin, never an agent key."""
        await self._h.request("DELETE", f"/v1/invitations/{invitation_id}", idempotency_key=idempotency_key)


class Oauth(_Resource):
    async def list_grants(self, *, cursor: str | None = None, limit: int | None = None) -> m.GrantList:
        """The organization's connected apps. Scope: key:admin, never an agent key."""
        return await self._h.request(
            "GET", "/v1/oauth/grants", model=m.GrantList, params={"cursor": cursor, "limit": limit}
        )

    def iter_grants(self, *, limit: int | None = None) -> AsyncIterator[m.Grant]:
        """Every connected app, following next_cursor."""
        return apaginate(self.list_grants, {"limit": limit})

    async def revoke_grant(self, grant_id: str, *, idempotency_key: str | None = None) -> None:
        """Revoke a connected app. Scope: key:admin, never an agent key."""
        await self._h.request("DELETE", f"/v1/oauth/grants/{grant_id}", idempotency_key=idempotency_key)


class OneTimeSends(_Resource):
    """One fax paid by card, with no wallet (the ``one-time-sends`` operations).

    A person pays on the hosted page of ``checkout`` and clicks the link mailed to them. Nothing here
    charges a card. The create answers ``status_token`` once. Pass it as ``order_token`` to read the order,
    open its checkout and mail the confirmation again from a client that has no key. A key of the order's
    organization needs no token."""

    async def config(self) -> m.OneTimeConfig:
        """Whether one-time sends are open, with the card and the limits. No key needed."""
        return await self._h.request("GET", "/v1/one-time-sends/config", model=m.OneTimeConfig)

    async def preview(
        self,
        *,
        file: bytes | str | Path | None = None,
        filename: str | None = None,
        content_type: str | None = None,
        text: str | None = None,
        text_format: str | None = None,
    ) -> m.OneTimeInspection:
        """Count the pages of a document before an order is made. Nothing is stored. It works without an
        API key.

        Pass exactly one of ``file`` or ``text``, as for ``create``. The answer has ``document_pages`` and
        the first page as a small PNG in ``thumbnail_png_base64``. A file the create would refuse raises
        the same error here, such as ``too_many_pages`` or ``encrypted_pdf``. With a key: fax:send."""
        if (file is None) == (text is None):
            raise ValueError("pass exactly one of file or text")
        if file is None:
            return await self._h.request(
                "POST",
                "/v1/one-time-sends/preview",
                model=m.OneTimeInspection,
                json={"text": text, "text_format": text_format},
            )
        name, data, ctype = one_time_file(file, filename, content_type)
        return await self._h.request(
            "POST",
            "/v1/one-time-sends/preview",
            model=m.OneTimeInspection,
            files={"file": (name, data, ctype)},
        )

    async def check_cover(
        self,
        *,
        sender_name: str | None = None,
        email: str | None = None,
        to: str | None = None,
        to_name: str | None = None,
        subject: str | None = None,
        message: str | None = None,
    ) -> m.OneTimeCoverRoom:
        """Measure the room the cover sheet leaves for its message, before an order is made. Nothing is
        stored. It works without an API key.

        Pass the cover fields typed so far, as ``create`` takes them, and leave out the rest. ``fits``
        says whether the message fits on the one cover page, and ``lines_left`` how many more lines
        fit. When it runs over, ``fits_chars`` is how much of its start fits. ``create`` refuses a
        cover that does not fit.

        ``to_name``, ``subject`` and ``message`` have the limits of ``create``: 120, 200 and 2,000
        characters, not counting spaces at either end. A longer one raises ``InvalidRequestError``,
        as ``create`` does."""
        body = m.OneTimeCoverCheck(
            sender_name=sender_name, email=email, to=to, to_name=to_name, subject=subject, message=message
        )
        return await self._h.request(
            "POST", "/v1/one-time-sends/cover-checks", model=m.OneTimeCoverRoom, json=body
        )

    async def create(
        self,
        *,
        to: str,
        sender_name: str,
        accept_aup: bool,
        email: str | None = None,
        file: bytes | str | Path | None = None,
        filename: str | None = None,
        content_type: str | None = None,
        text: str | None = None,
        text_format: str | None = None,
        to_name: str | None = None,
        subject: str | None = None,
        message: str | None = None,
        delete_after_send: bool | None = None,
        source_ref: str | None = None,
        idempotency_key: str | None = None,
    ) -> m.OneTimeOrderCreated:
        """Create an order from exactly one of ``file`` or ``text``. Nothing is charged or sent.

        ``file`` is the bytes or the path of a PDF, PNG, JPEG or TIFF and goes as multipart. ``text`` is
        plain text, or Markdown with ``text_format="markdown"``, and goes as JSON. ``accept_aup=True``
        accepts the acceptable use policy and the terms that ``config`` names. ``email`` is required
        without a key. A test key is refused: an order is always live. Scope with a key: fax:send."""
        if (file is None) == (text is None):
            raise ValueError("pass exactly one of file or text")
        fields: dict[str, Any] = {
            "to": to,
            "sender_name": sender_name,
            "accept_aup": accept_aup,
            "email": email,
            "to_name": to_name,
            "subject": subject,
            "message": message,
            "delete_after_send": delete_after_send,
            "source_ref": source_ref,
        }
        if file is None:
            body = {**fields, "text": text, "text_format": text_format}
            return await self._h.request(
                "POST",
                "/v1/one-time-sends",
                model=m.OneTimeOrderCreated,
                json=body,
                idempotency_key=idempotency_key,
            )
        name, data, ctype = one_time_file(file, filename, content_type)
        return await self._h.request(
            "POST",
            "/v1/one-time-sends",
            model=m.OneTimeOrderCreated,
            data=form_fields(fields),
            files={"file": (name, data, ctype)},
            idempotency_key=idempotency_key,
        )

    async def create_from_quote(
        self,
        *,
        quote_id: str,
        sender_name: str,
        accept_aup: bool | None = None,
        email: str | None = None,
        approval_id: str | None = None,
        delete_after_send: bool | None = None,
        source_ref: str | None = None,
        idempotency_key: str | None = None,
    ) -> m.OneTimeOrderCreated:
        """Turn a live quote the wallet does not cover into an order. Scope: fax:send, a live key.

        The price is the one-time price of the card, not the quote's. Paying by card does not replace
        approval: pass ``approval_id`` unless a delegated policy allows the send, or the answer is 403
        ``approval_required``.

        A key does not accept the terms for the payer, so ``accept_aup`` is optional and is sent only
        when given. The order answers ``aup_accepted`` false and a ``status_url``: hand that page to the
        person who pays. They accept the acceptable use policy and the terms there."""
        body: dict[str, Any] = {
            "quote_id": quote_id,
            "sender_name": sender_name,
            "accept_aup": accept_aup,
            "email": email,
            "approval_id": approval_id,
            "delete_after_send": delete_after_send,
            "source_ref": source_ref,
        }
        return await self._h.request(
            "POST",
            "/v1/one-time-sends/from-quote",
            model=m.OneTimeOrderCreated,
            json=body,
            idempotency_key=idempotency_key,
        )

    async def list(
        self, *, status: str | None = None, cursor: str | None = None, limit: int | None = None
    ) -> m.OneTimeOrderPage:
        """The organization's orders, newest first. A test key reads an empty list. Scope: fax:read."""
        params = {"status": status, "cursor": cursor, "limit": limit}
        return await self._h.request("GET", "/v1/one-time-sends", model=m.OneTimeOrderPage, params=params)

    def iter(self, *, status: str | None = None, limit: int | None = None) -> AsyncIterator[m.OneTimeOrder]:
        """Every order, following next_cursor."""
        return apaginate(self.list, {"status": status, "limit": limit})

    async def get(self, order_id: str, *, order_token: str | None = None) -> m.OneTimeOrder:
        """The order: its status, the step that is waiting in ``next``, and the fax once released.

        Read it with a key of the order's organization (scope fax:read) or with ``order_token``.

        A person at Fax for Agents can refund an order or release the hold on its card. The order then
        reads ``refunding`` with ``next`` ``wait``, and ``refunded`` once the whole charge went back. It
        reads ``canceled`` when the hold was released and nothing was charged. ``refund_pending_micro`` is
        a refund the payment provider has not confirmed yet. These statuses need API 1.21.0."""
        return await self._h.request(
            "GET", f"/v1/one-time-sends/{order_id}", model=m.OneTimeOrder, headers=token_header(order_token)
        )

    async def wait(
        self,
        order_id: str,
        *,
        until: str | Sequence[str] = "done",
        order_token: str | None = None,
        timeout: float = 300.0,
        interval: float = 3.0,
    ) -> m.OneTimeOrder:
        """Poll until ``next`` is ``until`` (``done`` by default), or the order is done.

        ``until`` is one of checkout, confirm, wait, done, or several. Returns the last order read, which
        may still be short of ``until`` when ``timeout`` ran out. A person pays and confirms, so allow
        minutes."""
        wanted = {until} if isinstance(until, str) else set(until)
        wanted.add("done")
        deadline = time.monotonic() + timeout
        order = await self.get(order_id, order_token=order_token)
        while order.next not in wanted and time.monotonic() < deadline:
            await asyncio.sleep(interval)
            order = await self.get(order_id, order_token=order_token)
        return order

    async def checkout(
        self,
        order_id: str,
        *,
        accept_aup: bool | None = None,
        order_token: str | None = None,
        idempotency_key: str | None = None,
    ) -> m.OneTimeCheckout:
        """Open the hosted card payment and return its ``checkout_url``. Scope with a key: fax:send.

        The card is held on that page, not charged. A failed fax costs nothing. A fax that stops part
        way is charged the price of the pages the carrier confirms, and the rest of the hold is released.
        A second call answers the same page while it can still be paid.

        An order whose ``aup_accepted`` is false needs ``accept_aup=True`` once: the person who pays
        accepts the acceptable use policy and the terms. The server takes it with ``order_token`` or a
        session, never from a key."""
        return await self._h.request(
            "POST",
            f"/v1/one-time-sends/{order_id}/checkout",
            model=m.OneTimeCheckout,
            json={"accept_aup": accept_aup},
            headers=token_header(order_token),
            idempotency_key=idempotency_key,
        )

    async def read_by_token(self, token: str) -> m.OneTimeConfirmSummary:
        """What a mailed confirmation link is for, without using it. No key needed.

        The token travels in the body, so it stays out of the address and of access logs. Nothing is
        consumed and nothing changes. Needs API 1.17.0."""
        return await self._h.request(
            "POST",
            "/v1/one-time-sends/by-token",
            model=m.OneTimeConfirmSummary,
            json=m.OneTimeConfirm(token=token),
        )

    async def get_by_token(self, token: str) -> m.OneTimeConfirmSummary:
        """Deprecated: use ``read_by_token``. The same read with the token in the path.

        A token in a path reaches access logs. The API keeps this route for older callers and marks it
        deprecated since 1.17.0."""
        warnings.warn(
            "one_time_sends.get_by_token is deprecated: use read_by_token, which posts the token",
            DeprecationWarning,
            stacklevel=2,
        )
        return await self._h.request(
            "GET", f"/v1/one-time-sends/by-token/{token}", model=m.OneTimeConfirmSummary
        )

    async def confirm(self, order_id: str, *, token: str) -> m.OneTimeConfirmed:
        """Confirm the order with the token of the mailed link. The fax is released. It takes no API key.

        The link works once. A repeat answers 409 ``link_used`` and sends nothing. The link of an order
        that was canceled answers 409 ``link_canceled``, since API 1.21.2."""
        return await self._h.request(
            "POST",
            f"/v1/one-time-sends/{order_id}/confirm",
            model=m.OneTimeConfirmed,
            json=m.OneTimeConfirm(token=token),
        )

    async def resend_confirmation(
        self, order_id: str, *, order_token: str | None = None, idempotency_key: str | None = None
    ) -> m.OneTimeOrder:
        """Mail the confirmation link again. At most three times per order and once in ten minutes."""
        return await self._h.request(
            "POST",
            f"/v1/one-time-sends/{order_id}/resend-confirmation",
            model=m.OneTimeOrder,
            json={},
            headers=token_header(order_token),
            idempotency_key=idempotency_key,
        )

    async def get_page(self, order_id: str, page_number: int, *, order_token: str | None = None) -> bytes:
        """One page of the order as PNG bytes. Page 1 is the cover sheet, then the document follows.

        ``preview.pages`` on the order says how many pages there are. A page that is not held any more
        raises ``NotFoundError``. Read it with a key of the order's organization (scope fax:read) or with
        ``order_token``."""
        data = await self._h.request(
            "GET", f"/v1/one-time-sends/{order_id}/pages/{page_number}", headers=token_header(order_token)
        )
        return bytes(data)

    async def get_receipt_pdf(self, order_id: str, *, order_token: str | None = None) -> bytes:
        """The receipt of the order's fax as a one-page PDF. 409 while the fax has not ended."""
        data = await self._h.request(
            "GET", f"/v1/one-time-sends/{order_id}/receipt.pdf", headers=token_header(order_token)
        )
        return bytes(data)


class AsyncClient:
    """The asynchronous Fax for Agents client. Use it as an async context manager or await ``close``."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        timeout: float = 60.0,
        max_retries: int = 3,
        backoff_base: float = 0.5,
        max_retry_after: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
        keyless: bool = False,
    ) -> None:
        """``keyless=True`` builds a client with no API key. It can call ``one_time_sends`` and nothing
        else: every other operation answers 401."""
        self.settings = Settings(
            api_key, base_url, timeout, max_retries, backoff_base, max_retry_after, keyless=keyless
        )
        self._h = AsyncHttp(self.settings, transport)
        self.identity = Identity(self._h)
        self.documents = Documents(self._h)
        self.quotes = Quotes(self._h)
        self.faxes = Faxes(self._h)
        self.webhooks = Webhooks(self._h)
        self.events = Events(self._h)
        self.billing = Billing(self._h)
        self.platform = Platform(self._h)
        self.sandbox = Sandbox(self._h)
        self.approvals = Approvals(self._h)
        self.policies = Policies(self._h)
        self.agents = Agents(self._h)
        self.inbox = Inbox(self._h)
        self.numbers = Numbers(self._h)
        self.projects = Projects(self._h)
        self.extractions = Extractions(self._h)
        self.organizations = Organizations(self._h)
        self.members = Members(self._h)
        self.oauth = Oauth(self._h)
        self.one_time_sends = OneTimeSends(self._h)

    async def me(self) -> m.Me:
        """Shortcut for ``identity.me()``."""
        return await self.identity.me()

    async def request(self, method: str, path: str, **kw: Any) -> Any:
        """Any operation the resources do not cover yet. Returns the parsed JSON (or bytes)."""
        return await self._h.request(method, path, **kw)

    async def close(self) -> None:
        await self._h.close()

    async def __aenter__(self) -> AsyncClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()
