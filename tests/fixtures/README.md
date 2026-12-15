# Response fixtures

These fixtures reconstruct response shapes from the 2026-11-02 SDK acceptance report and the server serializers.
They are synthetic examples, not captured production traffic. IDs and document text are test values.
Billing pages use those serializer shapes with controlled cursors to exercise pagination.

Server source revision: `b524ba640f34c784ad331ad9c5e9d8a4222d5253`.
Compared serializers include `faxes/service.py`, `billing/quotes.py`, `documents/service.py`, `numbers/service.py`,
`inbox/service.py`, `policies/service.py`, `billing/wallet.py` and `billing/ledger.py` under `src/faxforagents`.
Extraction fields come from `ocr/service.py`. Balance and capabilities come from their API routes.

The schema snapshot was retrieved from https://api.faxforagents.com/openapi.json on 2026-11-02, at version 1.5.0.
Documents, numbers, balance and policy records had no additional fields beyond the snapshot.
Policy evaluations also return usage when a policy applies.
Fax jobs, quotes, extraction pages and inbound summaries needed the route-documented additions.
Capabilities gains `one_time` from the updated snapshot.

At API 1.20.0, server revision `3c06d076f0f5cfe477c42b71857cbdda9767884e`, the number gains `email_pdf` from `numbers/service.py`.
The extraction page loses `cost_micro`, which `ocr/service.py` no longer sends.
At API 1.20.10, server revision `da29794e1fb66a7f1486680a08a5d16402aee435`, the top-up session gains `checkout_status` from `billing/wallet.py`.
It is null unless a read of an open top-up asks with `check_checkout=true`.
At API 1.21.0, server revision `a8e44c1174b926e359d9625847d4e347b98290cb`, the quote gains `live_amount_micro` from `billing/quotes.py`.
It is null for these test quotes, priced on launch-v1 while the card in force is launch-v3.
The number gains `included_with_workspace` from `numbers/service.py`, false for a test number.

## One-time sends (`one-time.json`)

Server source revision: `5bee3b046dbcb5bc0fbf98ae59c1a40a1c8c1434`, API 1.16.1.
`config` and `not_found` were recorded from `https://api.faxforagents.com` on 2026-11-12. Both routes answer without a key.
The other cases follow the serializers `order_json` and `job_block` in `onetime/service.py` and the answers in `api/routes/onetime.py`.
They are synthetic examples, not captured traffic: no order was created and no card was charged to make them.
The tests add the API 1.17.0 fields (`queue`, `aup_accepted`, `status_url`, `top_up_url`) on top of these cases.
Ids, addresses, the token and the checkout address are test values.
At API 1.21.0, server revision `a8e44c1174b926e359d9625847d4e347b98290cb`, each order gains `refund_pending_micro` from `onetime/service.py`.
It is 0 for an order that is not refunding.
At API 1.24.25, server revision `179a7ee309fff356f1eb22c6e2ab5aec7508caf3`, the top-up session gains `action_required_at` from `billing/wallet.py`.
The cases added at that release follow `project_json` in `projects/service.py` and `submission_json` in `numbers/requirements.py`.
The requirement fields are the made-up test list of `_sandbox_requirements`.
The balance of an API key bound to a project follows `_project_balance` in `api/routes/billing.py`.
The 3-D Secure answer follows `TopupAuthentication` with a top-up in `action_required`.
