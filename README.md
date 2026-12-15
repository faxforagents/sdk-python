<p align="center">
  <a href="https://faxforagents.com"><img src="https://faxforagents.com/brand/logo-512.png" width="88" alt="Fax for Agents"></a>
</p>

<h1 align="center">faxforagents</h1>

<p align="center">The Python client for <a href="https://faxforagents.com">Fax for Agents</a>, the fax API built for AI agents.</p>

<p align="center">
  <a href="https://faxforagents.com">Website</a> ·
  <a href="https://faxforagents.com/docs/quickstart/">Quickstart</a> ·
  <a href="https://faxforagents.com/docs/api/">API reference</a> ·
  <a href="https://faxforagents.com/docs/sdks/">SDKs</a> ·
  <a href="https://faxforagents.com/mcp/">MCP</a> ·
  <a href="https://app.faxforagents.com">Dashboard</a> ·
  <a href="https://faxforagents.com/pricing/">Pricing</a> ·
  <a href="https://faxforagents.com/changelog/">Changelog</a> ·
  <a href="https://faxforagents.com/affiliates/">Affiliate program</a> ·
  <a href="https://gitlab.com/faxforagents/sdk-python">GitLab</a>
</p>

<p align="center">
  <a href="https://pypi.org/project/faxforagents/"><img src="https://img.shields.io/pypi/v/faxforagents?label=pypi" alt="PyPI version"></a>
  <a href="https://github.com/faxforagents/sdk-python/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/faxforagents/sdk-python/ci.yml?branch=main&label=ci" alt="CI"></a>
  <a href="https://github.com/faxforagents/sdk-python/blob/main/LICENSE"><img src="https://img.shields.io/badge/licence-MIT-1f6feb" alt="MIT licence"></a>
  <a href="https://www.python.org"><img src="https://img.shields.io/badge/python-3.10%2B-3776ab" alt="Python 3.10+"></a>
</p>

Fax for Agents is a fax API, a hosted MCP server and SDKs built so AI agents can send and receive
faxes. It is made by JSB Holdings LLC and built by [Synapse](https://synapsereality.io/).

```bash
pip install faxforagents            # the client
pip install "faxforagents[cli]"     # plus the faxforagents command
```

Python 3.10 or later. Two dependencies, httpx and pydantic.

## Quickstart, against the sandbox

A test key (`ffa_test_...`) reaches the sandbox provider only. No carrier, no cost, nothing leaves the
box. The destination number picks the outcome. Keys are created in the dashboard at
<https://app.faxforagents.com> or with `POST /v1/api-keys`.

```python
import os
from faxforagents import Client

os.environ["FAXFORAGENTS_API_KEY"] = "ffa_test_..."      # or export it in the shell

with Client() as ffa:
    doc = ffa.documents.create(text="Hello from an agent.", filename="hello")
    print(doc.id, doc.page_count, doc.sha256[:12])

    quote = ffa.quotes.create(document_id=doc.id, to="+15550000001")
    print(quote.amount_micro, "micro, expires", quote.expires_at)

    fax = ffa.faxes.create(quote_id=quote.id)              # Idempotency-Key minted for you
    print(fax.id, fax.state)                               # queued, never delivered yet

    fax = ffa.faxes.wait(fax.id)                           # polls until a terminal state
    print(fax.state, fax.pages_sent, fax.evidence)         # delivered, 1, {...}

    for job in ffa.faxes.iter(state="failed"):             # follows next_cursor
        print(job.id, job.failure_code)
```

The same in async form, with `AsyncClient` and `await` on every call.

## What the client does for you

- Every mutating call carries an `Idempotency-Key`. When you pass none, a uuid4 is minted once per
  call and reused on every retry, so a retried send never creates a second fax. Pass
  `idempotency_key=` to pick your own.
- 429 and 5xx answers are retried up to three times. `Retry-After` is honoured. Connection errors and
  timeouts are retried the same way.
- Cursor-paginated fax, document, event, approval, inbox, extraction and billing lists have iterators
  that follow `next_cursor`.
- `documents.create(text=...)`, `markdown=...` or `html=...` renders on the server. HTML prints with
  scripts off and no network, inline CSS and `data:` images only, at most 2 MiB.
- `documents.upload(path)` runs the whole upload path for a PDF or an image (PNG, JPG, TIFF). It covers
  the upload session, the signed PUT with the content type read from the filename, the sha256 check and
  the document. An image becomes gray letter pages.
- `documents.create_upload(filename=..., size_bytes=...)` needs no `content_type`. The API reads the
  type from the filename and refuses a filename of another format at once with `unsupported_format`.
- `billing.statement()` reads the wallet one line per event, with the balance after each line.
  `type=` keeps one type of line, and `kind=`, its older name, still works. `billing.statement_csv()`
  returns the same lines as CSV text.
- `faxes.list(q=...)` finds a fax by its number or by the start of its id. `documents.list(q=...)` finds
  a document by file name, or a received fax's file by the sender's number.
- `faxes.list(created_after=..., created_before=...)` keeps the jobs created in a time range, given in
  ISO 8601. The start is included and the end is left out.
- `organizations.fax_history_csv()` and `organizations.audit_csv()` return the records export of the
  Agent workspace plan as CSV text, for a range of UTC days. Without the plan they raise `ScopeError`
  with the code `workspace_required`.
- A test quote is free. Its `live_amount_micro` says what the same fax costs with a live key.
- `billing.list_subscriptions()` names `ends_at` on each subscription, when the Agent workspace ends without
  another charge. A second `billing.create_subscription_checkout()` raises `ConflictError`, whose `reason`
  is `plan_active` or `checkout_open`.
- `one_time_sends.preview(file=...)` counts the pages of a document before any order exists, with no key.
  `one_time_sends.check_cover(message=...)` says whether a cover message fits on its page.
- `billing.get_topup_session(id, check_checkout=True)` asks Stripe about the hosted Checkout of an open
  top-up. `checkout_status` reads `open`, `complete`, `processing` or `expired` while the wallet waits
  for Stripe's event.
- `projects` gives each of your customers a project inside one organization. `identity.create_api_key`,
  `agents.create` and `webhooks.create` take `project_id` to bind a key, an agent or a webhook to it.
  `projects.usage(project_id, interval="month")` reads one project's faxes, pages and spend.
- An API key bound to a project never reads the wallet. `billing.balance()` then reads `scope` `project`,
  and `available_micro` is what the project's budgets leave, or `None` without one.
- A number in SE, GB or DE needs the holder's details and documents. `numbers.requirements("SE")` names
  them. `numbers.create_requirement_submission`, `update_requirement_submission`,
  `upload_requirement_document` and `submit_requirement_submission` hand them in. Pass the submission's id to
  `numbers.create_order(requirement_submission_id=...)`.
- `billing.authenticate_topup_session(id)` answers the page where a cardholder confirms an automatic
  top-up with their bank. The top-up reads `action_required` until then.
- `faxes.wait(fax_id)` and `approvals.wait(approval_id)` poll with a timeout.
- `verify_webhook(secret, headers, body)` checks the Standard Webhooks signature on a delivery.
- Models are pydantic v2, generated from the public OpenAPI document. Money is an integer count of
  USD micro-units (`39000` is $0.039). Timestamps are UTC strings.

For raw HTTP upload completion, send a JSON object even when you omit the checksum.

```bash
curl -X POST "https://api.faxforagents.com/v1/uploads/$UPLOAD_ID/complete" \
  -H "Authorization: Bearer $FAXFORAGENTS_API_KEY" \
  -H "Content-Type: application/json" -d '{}'
```

## Resources

Method names are the operationIds of the [OpenAPI document](https://github.com/faxforagents/openapi),
shortened by their resource. The reference at <https://faxforagents.github.io/openapi/> names the scope
each call needs.

| Resource | Calls |
|---|---|
| `ffa.identity` | `me`, `list_api_keys`, `create_api_key`, `rotate_api_key`, `revoke_api_key` |
| `ffa.documents` | `create`, `upload`, `create_upload`, `put_upload_content`, `complete_upload`, `cancel_upload`, `list`, `iter`, `get`, `rename`, `delete`, `get_validation`, `get_download`, `download`, `list_pages` |
| `ffa.quotes` | `create`, `get` |
| `ffa.faxes` | `create`, `list`, `iter`, `get`, `wait`, `list_events`, `list_attempts`, `get_receipt`, `get_receipt_pdf`, `cancel` |
| `ffa.webhooks` | `list`, `create`, `update`, `delete`, `rotate_secret`, `test`, `list_deliveries`, `get_delivery`, `replay_delivery` |
| `ffa.events` | `list`, `iter` |
| `ffa.billing` | `balance`, `list_ledger`, `iter_ledger`, `statement`, `iter_statement`, `statement_csv`, `iter_topup_sessions`, `iter_invoices`, settings, top-ups, `cancel_topup_session`, `authenticate_topup_session`, auto top-ups, budgets, `delete_budget`, `usage`, exports, invoices, `get_invoice_receipt`, `get_topup_receipt`, `get_rate`, subscriptions, `create_portal_session` |
| `ffa.platform` | `capabilities`, `service_status` |
| `ffa.sandbox` | `list_scenarios`, `create_scenario`, `create_inbound_fax`, `reset` |
| `ffa.approvals` | `request`, `request_help`, `list`, `iter`, `get`, `wait`, `approve`, `reject`, `revoke` |
| `ffa.policies` | `list`, `create`, `effective`, `get_auto_send`, `set_auto_send`, `get`, `update`, `list_versions`, `evaluate`, `check_rules` |
| `ffa.agents` | `list`, `create`, `get`, `update`, `archive`, `create_key`, `activity` |
| `ffa.inbox` | `list`, `iter`, `get`, `update`, `delete`, `get_download`, `download` |
| `ffa.numbers` | `coverage`, `inventory`, `create_order`, `list_orders`, `get_order`, `dismiss_order`, `cancel_order`, `list`, `get`, `update`, `release`, `check_portability`, `list_port_orders`, `create_port_order`, `get_port_order`, `create_port_out_request`, `verify_sender`, `requirements`, `list_requirement_submissions`, `create_requirement_submission`, `get_requirement_submission`, `update_requirement_submission`, `upload_requirement_document`, `submit_requirement_submission` |
| `ffa.projects` | `list`, `create`, `get`, `update`, `usage` |
| `ffa.extractions` | `create`, `list`, `iter`, `get`, `correct`, `classify`, `list_classifications`, `iter_classifications`, `get_classification`, `summarize`, `list_summaries`, `iter_summaries`, `get_summary`, `list_schemas`, `create_schema`, `get_schema` |
| `ffa.organizations` | `list`, `current`, `update_current`, `request_data_export`, `request_data_deletion`, `list_data_requests`, `withdraw_data_deletion`, `download_export_archive`, `fax_history_csv`, `audit_csv` |
| `ffa.members` | `list`, `update`, `remove`, `list_invitations`, `invite`, `resend_invitation`, `link_invitation`, `revoke_invitation` |
| `ffa.oauth` | `list_grants`, `iter_grants`, `revoke_grant` |
| `ffa.one_time_sends` | `config`, `preview`, `check_cover`, `create`, `create_from_quote`, `list`, `iter`, `get`, `get_page`, `wait`, `checkout`, `read_by_token`, `confirm`, `resend_confirmation`, `get_receipt_pdf` |

`ffa.request("GET", "/v1/anything")` reaches an operation the resources do not cover yet.

## States

A fax job is `queued`, `active`, `partial`, `failed`, `unknown` or `delivered`. `delivered` is written
only when the carrier's evidence is on the attempt, and `fax.evidence` holds it. `partial` and
`unknown` never retransmit on their own. Whether to resend is a human decision.

Sandbox destinations: `+15550000001` delivered, `+15550000002` busy then delivered, `+15550000003`
partial (a one-page fax ends failed), `+15550000004` no answer, `+15550000005` unknown, `+15550000006` provider timeout,
`+15550000007` invalid number. Any other `+1` number is delivered.

## Errors

```python
from faxforagents import APIError, RateLimitedError

try:
    fax = ffa.faxes.create(quote_id=quote.id)
except RateLimitedError as exc:
    print("retry in", exc.retry_after)
except APIError as exc:
    print(exc.code, exc.message, exc.correlation_id)   # quote_expired, insufficient_balance, approval_required
```

`AuthenticationError` (401), `ScopeError` (403), `NotFoundError` (404), `ConflictError` (409),
`PaymentRequiredError` (402), `InvalidRequestError` (400, 422), `RateLimitedError` (429) and
`ServerError` (5xx) are all `APIError`. `APIConnectionError` and `APITimeoutError` mean the API was
not reached.

`PaymentRequiredError.environment` is `live` or `test`, the environment of the refused wallet. Test credit
cannot be bought, so hand `top_up_url` to a person only on a live refusal.

`NotFoundError.field` names the id that was not found when the API says which: on a quote it is
`document_id` or `from`. `ConflictError.state` is the state of a fax whose receipt was asked for
before the fax ended. `ConflictError.reason` says why a call was refused, such as `checkout_open` when a
payment page of the Agent workspace is still open. Each is `None` when the API sent no such detail.

Every refusal is the same envelope, a 422 for a field that fails validation included. A 413
`payload_too_large` is a plain `APIError`: the body is over the limit of its route. The published
limits are in one table at <https://faxforagents.com/docs/limits/>.

## Approvals

A live send needs either a human approval bound to the quote or a delegated policy that allows it.

```python
req = ffa.approvals.request(quote.id)          # a person is mailed
req = ffa.approvals.wait(req.id)               # pending until they decide
if req.status == "approved":
    fax = ffa.faxes.create(quote_id=quote.id, approval_id=req.id)
```

An agent's own API key can never approve. `ffa.policies.evaluate(quote_id=...)` is a dry run that says
whether a policy would allow the send.

An API key for a connected app used over stdio, such as the Gemini CLI extension, is created with
`connected_app=True`. The organization's auto-send setting (`ffa.policies.get_auto_send`) then binds it like
an OAuth connection. An agent's API key cannot carry the flag.

```python
key = ffa.identity.create_api_key("gemini", scopes=["fax:send"], connected_app=True)
key.connected_app                              # True, also on ffa.identity.list_api_keys()
```

## One fax by card

A person with one fax to send needs no wallet and no key. `one_time_sends` makes an order, opens a hosted
card payment and follows the order until the fax ends. The person pays on the hosted page and clicks the
link mailed to them. The client never sees a card.

```python
from faxforagents import Client

with Client(keyless=True) as ffa:                 # no API key: only one_time_sends answers
    config = ffa.one_time_sends.config()          # open here? the card and the limits
    order = ffa.one_time_sends.create(
        to="+12025550123",
        sender_name="Dana Example",
        email="dana@example.com",                 # the confirmation link and the receipt go here
        accept_aup=True,                          # the policy and terms that config names
        file="form.pdf",                          # or text="...", text_format="markdown"
    )
    token = order.status_token                    # answered once: keep it
    page = ffa.one_time_sends.checkout(order.id, order_token=token)
    print(page.checkout_url)                      # the person pays here, then clicks the mailed link
    order = ffa.one_time_sends.wait(order.id, order_token=token, timeout=1800)
    print(order.status, order.fax["state"] if order.fax else None)
    pdf = ffa.one_time_sends.get_receipt_pdf(order.id, order_token=token)
```

`order.next` names the step that is waiting: `checkout`, `confirm`, `wait` or `done`. `wait` polls until
`done`, or until the step you pass as `until`. The card is held at checkout. A failed fax costs nothing,
and a fax that stops part way costs the price of the pages the carrier confirms.

A person at Fax for Agents can refund an order or release the hold on its card. The order then reads
`refunding` until the refund is confirmed and `refunded` after. It reads `canceled` when the hold was
released and nothing was charged. `refund_pending_micro` is a refund the payment provider has not
confirmed yet.

The status token goes in the `X-FFA-Order-Token` header. It reads the order, opens its checkout, mails
the confirmation again and downloads the receipt. A client with a live key of the order's organization
needs no token. A test key is refused: an order is always live.

With a live key, `create_from_quote` turns a quote the wallet does not cover into an order.

```python
from faxforagents import PaymentRequiredError

try:
    fax = ffa.faxes.create(quote_id=quote.id, approval_id=approval_id)
except PaymentRequiredError as exc:
    print(exc.top_up_url)                         # where a person adds funds to the wallet
    offer = exc.one_time_offer                    # None when this send has no card path
    if offer:
        print(offer["amount_micro"])              # the one-time price of this document
        order = ffa.one_time_sends.create_from_quote(
            quote_id=quote.id, sender_name="Dana Example", approval_id=offer["approval_id"]
        )
        print(order.status_url)                   # hand this page to the person who pays
```

Paying by card does not replace approval. With a key, a card order must have an approval or a
delegated policy, as a wallet send does. Pass the approval as `approval_id`. Without either the answer is 403
`approval_required`.

The person who pays accepts the acceptable use policy and the terms on the order page, never the key.
With a key, the order answers `aup_accepted` false and a `status_url`. Give that link to the payer.
On a page of your own, `checkout(order.id, order_token=token, accept_aup=True)` records the payer's
acceptance and opens the payment.

`order.queue` and `config().queue` tell whether a fax would wait for a carrier line, with `jobs_ahead`
and `estimated_wait_minutes`. A queued order is kept and sent in turn.

`confirm(order_id, token=...)` and `read_by_token(token)` serve a page of your own that receives the
mailed link. `read_by_token` posts the token, so it stays out of the address. `get_by_token` still
works and is deprecated. The amounts are on the [pricing page](https://faxforagents.com/pricing/)
and in `config().routes`, in micro-units.

## Webhooks

```python
from faxforagents import verify_webhook, parse_event, SignatureError

try:
    event_id = verify_webhook(secret, request.headers, request.body)
except SignatureError:
    return 400
event = parse_event(request.body)              # event.type is fax.delivered, fax.failed, fax.received...
```

Verify on the raw bytes. Store `event_id` to drop a redelivery you already handled. During a secret
rotation two signatures arrive for 24 hours and either one verifies.

`faxforagents.webhooks.verify` is an alias of `verify_webhook`. Both names accept the same arguments.

## The command

```bash
export FAXFORAGENTS_API_KEY=ffa_test_...
faxforagents documents upload letter.pdf        # or .png, .jpg, .tiff, .html, .md, .txt
faxforagents fax quote --document doc_... --to +15550000001
faxforagents fax send --quote quote_... --wait
faxforagents fax list --state failed
faxforagents inbox list
faxforagents approvals list --status pending
faxforagents balance
faxforagents sandbox scenario partial --to +12025550100
```

Every command takes `--json` for the raw answer.

## Prices

Price card launch-v3 is effective from 2026-11-12. $0.039 per page sent, $0.019 per page received.
$2 per number per month, $19 per month for the Agent workspace. With a test key, every page costs 0.
`ffa.platform.capabilities()` returns the card in force. One fax by card has its own price:
`ffa.one_time_sends.config()` returns it.

## Working on this repository

```bash
pip install -e ".[dev,cli]"
pytest -q                                   # unit tests, respx fixtures, no network
FAXFORAGENTS_API_KEY=ffa_test_... pytest -q -m live    # one real sandbox send
python scripts/gen_models.py --check        # models.py matches spec/openapi.yaml
ruff check src tests && mypy src
sh scripts/truthcheck.sh
```

`spec/openapi.yaml` follows the public document at API version 1.24.25. It has the same 180 operations and no schema that document lacks.
It also declares fields a route returns beyond the public schemas, in `InboxItemSummary` and `ExtractionPage`.
0.5.0 removed the two validation error schemas, because the server never sent that shape.
0.6.0 removed two cost fields of an extraction, because the server stopped sending them.
0.8.0 replaced five fields it had declared itself with the public ones, such as `Quote.policy_evaluation`.
0.9.0 leaves `Delivery.webhook_deleted` optional, where the public document requires it.
0.10.0 removed the 70 schemas of earlier server documents that no operation reaches, such as those of the admin console.
0.11.0 leaves `SubscriptionList.plan` optional, where the public document requires it.
0.11.1 leaves `Subscription.cancel_at` and `Subscription.ends_at` optional, where the public document requires them.
0.12.0 leaves `environment` in the details of `InsufficientBalance` optional, where the public document requires it.
`scripts/gen_models.py` writes a model only for a schema an operation reaches, through its paths, a shared response or a field.
If a refresh brings in a schema that no operation reaches, it gets no model and `tests/test_removed_models.py` fails.
To refresh it, merge the public document while preserving existing declarations, then run `uv run python scripts/gen_models.py`.
Keep new response fields optional so older payloads and existing callers remain valid.
The schema drift test compares every saved schema property with the generated declarations without network access.

## Licence

MIT. See [LICENSE](LICENSE). Security reports go to hello@faxforagents.com, see [SECURITY.md](SECURITY.md).
