"""The sync and async clients expose the same resources, methods and signatures."""

from __future__ import annotations

import inspect
from pathlib import Path

import yaml

from faxforagents import async_client, client

RESOURCES = [
    "identity",
    "documents",
    "quotes",
    "faxes",
    "webhooks",
    "events",
    "billing",
    "platform",
    "sandbox",
    "approvals",
    "policies",
    "agents",
    "inbox",
    "numbers",
    "projects",
    "extractions",
    "organizations",
    "members",
    "oauth",
    "one_time_sends",
]


def class_name(resource: str) -> str:
    return "".join(part.capitalize() for part in resource.split("_"))


def public_methods(cls: type) -> dict[str, inspect.Signature]:
    out = {}
    for name, fn in inspect.getmembers(cls, inspect.isfunction):
        if name.startswith("_"):
            continue
        sig = inspect.signature(fn)
        out[name] = sig.replace(return_annotation=inspect.Signature.empty)
    return out


def test_resources_match() -> None:
    for name in RESOURCES:
        sync_cls = getattr(client, class_name(name))
        async_cls = getattr(async_client, class_name(name))
        s, a = public_methods(sync_cls), public_methods(async_cls)
        assert s.keys() == a.keys(), name
        for method in s:
            assert str(s[method]) == str(a[method]), f"{name}.{method}"
            if method.startswith("iter"):
                assert not inspect.iscoroutinefunction(getattr(async_cls, method))
            else:
                assert inspect.iscoroutinefunction(getattr(async_cls, method)), f"{name}.{method}"


def test_every_operation_has_a_method() -> None:
    """Every operationId of spec/openapi.yaml is reachable through a resource, signed URLs through helpers."""
    spec = yaml.safe_load(Path("spec/openapi.yaml").read_text(encoding="utf-8"))
    covered = {
        "get_me": "identity.me",
        "list_api_keys": "identity.list_api_keys",
        "create_api_key": "identity.create_api_key",
        "rotate_api_key": "identity.rotate_api_key",
        "revoke_api_key": "identity.revoke_api_key",
        "create_upload": "documents.create_upload",
        "put_upload_content": "documents.put_upload_content",
        "complete_upload": "documents.complete_upload",
        "cancel_upload": "documents.cancel_upload",
        "create_document": "documents.create",
        "list_documents": "documents.list",
        "get_document": "documents.get",
        "rename_document": "documents.rename",
        "delete_document": "documents.delete",
        "get_document_validation": "documents.get_validation",
        "get_document_download": "documents.get_download",
        "get_document_content": "documents.download",
        "list_document_pages": "documents.list_pages",
        "get_document_page_content": "documents.list_pages",
        "create_fax_quote": "quotes.create",
        "get_fax_quote": "quotes.get",
        "create_fax": "faxes.create",
        "list_faxes": "faxes.list",
        "get_fax": "faxes.get",
        "list_fax_events": "faxes.list_events",
        "list_fax_attempts": "faxes.list_attempts",
        "get_fax_receipt": "faxes.get_receipt",
        "get_fax_receipt_pdf": "faxes.get_receipt_pdf",
        "cancel_fax": "faxes.cancel",
        "list_webhooks": "webhooks.list",
        "create_webhook": "webhooks.create",
        "update_webhook": "webhooks.update",
        "delete_webhook": "webhooks.delete",
        "rotate_webhook_secret": "webhooks.rotate_secret",
        "test_webhook": "webhooks.test",
        "list_webhook_deliveries": "webhooks.list_deliveries",
        "get_webhook_delivery": "webhooks.get_delivery",
        "replay_webhook_delivery": "webhooks.replay_delivery",
        "list_events": "events.list",
        "get_balance": "billing.balance",
        "list_ledger": "billing.list_ledger",
        "get_statement": "billing.statement",
        "get_statement_csv": "billing.statement_csv",
        "get_billing_settings": "billing.get_settings",
        "patch_billing_settings": "billing.patch_settings",
        "create_topup_session": "billing.create_topup_session",
        "list_topup_sessions": "billing.list_topup_sessions",
        "get_topup_session": "billing.get_topup_session",
        "cancel_topup_session": "billing.cancel_topup_session",
        "get_topup_receipt": "billing.get_topup_receipt",
        "authenticate_topup_session": "billing.authenticate_topup_session",
        "list_auto_topups": "billing.list_auto_topups",
        "create_auto_topup": "billing.create_auto_topup",
        "delete_auto_topup": "billing.delete_auto_topup",
        "list_budgets": "billing.list_budgets",
        "create_budget": "billing.create_budget",
        "patch_budget": "billing.patch_budget",
        "delete_budget": "billing.delete_budget",
        "get_usage": "billing.usage",
        "create_usage_export": "billing.create_usage_export",
        "get_usage_export": "billing.get_usage_export",
        "get_usage_export_content": "billing.get_usage_export",
        "list_invoices": "billing.list_invoices",
        "get_invoice": "billing.get_invoice",
        "get_invoice_receipt": "billing.get_invoice_receipt",
        "create_subscription_checkout": "billing.create_subscription_checkout",
        "list_subscriptions": "billing.list_subscriptions",
        "create_portal_session": "billing.create_portal_session",
        "get_billing_rate": "billing.get_rate",
        "get_capabilities": "platform.capabilities",
        "get_service_status": "platform.service_status",
        "list_sandbox_scenarios": "sandbox.list_scenarios",
        "create_sandbox_scenario": "sandbox.create_scenario",
        "create_sandbox_inbound_fax": "sandbox.create_inbound_fax",
        "reset_sandbox_data": "sandbox.reset",
        "create_approval_request": "approvals.request",
        "list_approval_requests": "approvals.list",
        "get_approval_request": "approvals.get",
        "approve_request": "approvals.approve",
        "reject_request": "approvals.reject",
        "revoke_approval": "approvals.revoke",
        "list_policies": "policies.list",
        "create_policy": "policies.create",
        "get_effective_policies": "policies.effective",
        "get_auto_send": "policies.get_auto_send",
        "put_auto_send": "policies.set_auto_send",
        "get_policy": "policies.get",
        "update_policy": "policies.update",
        "list_policy_versions": "policies.list_versions",
        "create_policy_evaluation": "policies.evaluate",
        "create_policy_rule_check": "policies.check_rules",
        "list_agents": "agents.list",
        "create_agent": "agents.create",
        "get_agent": "agents.get",
        "update_agent": "agents.update",
        "archive_agent": "agents.archive",
        "create_agent_key": "agents.create_key",
        "get_agent_activity": "agents.activity",
        "list_inbox": "inbox.list",
        "get_inbox_item": "inbox.get",
        "update_inbox_item": "inbox.update",
        "delete_inbox_item": "inbox.delete",
        "get_inbox_download": "inbox.get_download",
        "get_inbox_content": "inbox.download",
        "get_coverage": "numbers.coverage",
        "get_number_inventory": "numbers.inventory",
        "create_number_order": "numbers.create_order",
        "list_number_orders": "numbers.list_orders",
        "get_number_order": "numbers.get_order",
        "dismiss_number_order": "numbers.dismiss_order",
        "cancel_number_order": "numbers.cancel_order",
        "get_number_requirements": "numbers.requirements",
        "list_requirement_submissions": "numbers.list_requirement_submissions",
        "create_requirement_submission": "numbers.create_requirement_submission",
        "get_requirement_submission": "numbers.get_requirement_submission",
        "update_requirement_submission": "numbers.update_requirement_submission",
        "upload_requirement_document": "numbers.upload_requirement_document",
        "submit_requirement_submission": "numbers.submit_requirement_submission",
        "list_numbers": "numbers.list",
        "get_number": "numbers.get",
        "update_number": "numbers.update",
        "create_release_request": "numbers.release",
        "create_portability_check": "numbers.check_portability",
        "list_port_orders": "numbers.list_port_orders",
        "create_port_order": "numbers.create_port_order",
        "get_port_order": "numbers.get_port_order",
        "create_port_out_request": "numbers.create_port_out_request",
        "create_sender_verification": "numbers.verify_sender",
        "list_projects": "projects.list",
        "create_project": "projects.create",
        "get_project": "projects.get",
        "update_project": "projects.update",
        "get_project_usage": "projects.usage",
        "create_extraction": "extractions.create",
        "list_extractions": "extractions.list",
        "get_extraction": "extractions.get",
        "create_correction": "extractions.correct",
        "create_classification": "extractions.classify",
        "list_classifications": "extractions.list_classifications",
        "get_classification": "extractions.get_classification",
        "create_document_summary": "extractions.summarize",
        "list_document_summaries": "extractions.list_summaries",
        "get_document_summary": "extractions.get_summary",
        "list_extraction_schemas": "extractions.list_schemas",
        "create_extraction_schema": "extractions.create_schema",
        "get_extraction_schema": "extractions.get_schema",
        "list_organizations": "organizations.list",
        "get_current_organization": "organizations.current",
        "update_current_organization": "organizations.update_current",
        "request_data_export": "organizations.request_data_export",
        "request_data_deletion": "organizations.request_data_deletion",
        "list_data_requests": "organizations.list_data_requests",
        "withdraw_data_deletion": "organizations.withdraw_data_deletion",
        "download_export_archive": "organizations.download_export_archive",
        "get_fax_history_csv": "organizations.fax_history_csv",
        "get_audit_csv": "organizations.audit_csv",
        "list_members": "members.list",
        "update_member": "members.update",
        "remove_member": "members.remove",
        "list_invitations": "members.list_invitations",
        "create_invitation": "members.invite",
        "resend_invitation": "members.resend_invitation",
        "link_invitation": "members.link_invitation",
        "revoke_invitation": "members.revoke_invitation",
        "list_oauth_grants": "oauth.list_grants",
        "revoke_oauth_grant": "oauth.revoke_grant",
        "get_one_time_config": "one_time_sends.config",
        "preview_one_time_document": "one_time_sends.preview",
        "create_one_time_cover_check": "one_time_sends.check_cover",
        "create_one_time_order": "one_time_sends.create",
        "create_one_time_order_from_quote": "one_time_sends.create_from_quote",
        "list_one_time_orders": "one_time_sends.list",
        "get_one_time_order": "one_time_sends.get",
        "get_one_time_order_page": "one_time_sends.get_page",
        "get_one_time_order_by_token": "one_time_sends.get_by_token",
        "read_one_time_order_by_token": "one_time_sends.read_by_token",
        "create_one_time_checkout": "one_time_sends.checkout",
        "confirm_one_time_order": "one_time_sends.confirm",
        "resend_one_time_confirmation": "one_time_sends.resend_confirmation",
        "get_one_time_receipt_pdf": "one_time_sends.get_receipt_pdf",
    }
    ids = {op["operationId"] for ops in spec["paths"].values() for op in ops.values()}
    assert ids == set(covered), ids ^ set(covered)
    c = client.Client("ffa_test_x")
    for target in covered.values():
        res, meth = target.split(".")
        assert callable(getattr(getattr(c, res), meth)), target
