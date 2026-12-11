from __future__ import annotations

from typing import Any

from .resilience import ResilientGateway
from .trace import TraceWriter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from .fallback import insufficient_evidence_output

async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Implement the L3A coordinator and specialist-agent workflow here.

    The starter kit intentionally does not generate a fallback answer: submitting an
    invented answer or evidence reference would violate the evidence contract.

    ``gateway`` is idempotent and retries transient failures (see resilience.py):
    - ``await gateway.call(...)`` raises ``GatewayError`` when a source stays unreachable;
      the CLI then writes an ``insufficient_evidence`` fallback for the case.
    - ``await gateway.try_call(...)`` returns a ``ToolOutcome`` instead, so an agent can
      degrade (e.g. ``needs_investigation``) while keeping the evidence it did receive.
    An optional LLM goes through ``llm_gateway.build_llm_gateway_from_env()`` and must always
    be given a rule-based ``fallback``.
    """


    case_id = case["case_id"]
    refs: list[str] = []
    result = insufficient_evidence_output(case_id, reason="MISSING_EVIDENCE")
    entities = result["affected_entities"]
    refund_lines = result["financial_resolution"]["refund_lines"]

    def emit(event_type, actor, **fields):
        trace.emit(case_id=case_id, event_type=event_type, actor=actor, **fields)

    async def lookup(agent, tool, **params):
        emit("task_assigned", "coordinator", target=agent, decision_code=tool.upper())
        outcome = await gateway.try_call(tool, case_id=case_id, **params)
        if not outcome.ok or outcome.evidence is None:
            emit("handoff", agent, target="coordinator", decision_code="SOURCE_UNAVAILABLE")
            return None

        evidence = outcome.evidence
        ref = evidence["evidence_ref"]
        if ref not in refs:
            refs.append(ref)
        emit("tool_result_consumed", agent, tool_name=tool, evidence_refs=[ref])
        emit("handoff", agent, target="coordinator", decision_code="LOOKUP_COMPLETE")
        return evidence["data"]

    def finish(reason=None):
        if reason:
            output = insufficient_evidence_output(
                case_id, reason=reason, evidence_refs=refs
            )
        else:
            total = sum(cents(line["amount_brl"]) for line in refund_lines)
            result["financial_resolution"]["recommended_refund_brl"] = total / 100
            result["evidence_refs"] = refs
            output = result

        emit(
            "verification_completed",
            "verifier",
            decision_code=reason or "PASS",
            evidence_refs=output["evidence_refs"],
        )
        return output

    def cents(value):
        return int((Decimal(str(value)) * 100).to_integral_value())

    def timestamp(value):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

    def ids(rows, key):
        return list(dict.fromkeys(row[key] for row in rows if row.get(key)))

    def refund(reason, amount, entity_id):
        if amount > 0:
            refund_lines.append({
                "reason_code": reason,
                "amount_brl": amount / 100,
                "entity_id": entity_id,
            })

    order_ids = case.get("referenced_order_ids", [])
    if len(order_ids) != 1:
        return finish("EXPECTED_ONE_ORDER_ID")

    order_id = order_ids[0]
    order = await lookup("order-agent", "get_order", order_id=order_id)
    if order is None:
        return finish("ORDER_SOURCE_UNAVAILABLE")
    if order.get("found") is False:
        return finish("ORDER_NOT_FOUND")

    entities["order_ids"] = [order_id]
    order_status = order["order_status"]
    message = case["customer_message"].casefold()
    refund_claim = any(phrase in message for phrase in (
        "where is the refund", "received my refund",
    ))
    nonreceipt_claim = "never received order" in message
    delivery_claim = nonreceipt_claim or any(phrase in message for phrase in (
        "late", "promised date",
    ))

    status = "action_required"
    party_id = None

    if refund_claim:
        data = await lookup("refund-agent", "get_refunds", order_id=order_id)
        if not data or len(data["refunds"]) != 1:
            return finish("REFUND_RECORD_UNAVAILABLE")
        record = data["refunds"][0]

        policy = await lookup("policy-agent", "get_policy", topic="refund_sla")
        if not policy:
            return finish("REFUND_SLA_UNAVAILABLE")

        entities["payment_references"] = ids([record], "payment_reference")
        party = "payment_provider"

        if record["status"] == "failed" and policy.get("failed_refund"):
            issue, action = "refund_failed", "REISSUE_REFUND"
            refund("FAILED_REFUND", cents(record["amount"]), record["refund_id"])
        elif (
            record["status"] == "pending"
            and policy.get("pending_within_sla")
            and policy.get("processing_days") is not None
        ):
            deadline = timestamp(record["requested_at"]) + timedelta(
                days=policy["processing_days"]
            )
            if timestamp(case["received_at"]) > deadline:
                return finish("REFUND_PAST_SLA")
            issue, action = "refund_pending", "INFORM_REFUND_ETA"
            status = "no_action"
        else:
            return finish("REFUND_STATUS_UNRESOLVED")

    elif delivery_claim:
        shipment = await lookup("shipment-agent", "get_shipment", order_id=order_id)
        policy = await lookup("policy-agent", "get_policy", topic="late_delivery")
        if not shipment or shipment.get("found") is False or not policy:
            return finish("DELIVERY_EVIDENCE_UNAVAILABLE")

        entities["shipment_ids"] = ids([shipment], "shipment_id")
        order_delivery = order.get("order_delivered_customer_date")
        carrier_delivery = shipment.get("delivered_at")
        if order_delivery and carrier_delivery and (
            timestamp(order_delivery) != timestamp(carrier_delivery)
        ):
            sources = await lookup("policy-agent", "get_policy", topic="data_sources")
            if not sources or "shipment" not in sources.get("delivery_date", "").lower():
                return finish("DELIVERY_SOURCE_CONFLICT")
            result["data_conflicts"].append({
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "PREFER_CARRIER_TRACKING",
            })

        delivered = carrier_delivery or order_delivery
        estimated = order.get("order_estimated_delivery_date")
        if not delivered or (not nonreceipt_claim and not estimated):
            return finish("DELIVERY_DATES_UNAVAILABLE")

        # Nonreceipt is contradicted by a delivery record. Lateness uses calendar days.
        if nonreceipt_claim or timestamp(delivered).date() <= timestamp(estimated).date():
            issue, action = "unsupported_claim", "EXPLAIN_DELIVERY_RECORD"
            status, party = "no_action", "unknown"
        else:
            data = await lookup("order-agent", "get_order_items", order_id=order_id)
            items = data["items"] if data else []
            handed_off = shipment.get("handed_to_carrier_at")
            if (
                not items or not handed_off
                or any(not item.get("shipping_limit_date") for item in items)
                or not policy.get("compensation") or not policy.get("responsibility")
            ):
                return finish("LATE_DELIVERY_CAUSE_UNRESOLVED")

            entities["item_ids"] = ids(items, "item_id")
            entities["seller_ids"] = ids(items, "seller_id")
            last_item = max(items, key=lambda item: timestamp(item["shipping_limit_date"]))
            if timestamp(handed_off) > timestamp(last_item["shipping_limit_date"]):
                issue, party = "late_delivery_seller", "seller"
                party_id = last_item["seller_id"]
            else:
                issue, party = "late_delivery_logistics", "logistics_provider"
                party_id = shipment.get("carrier_id")
            action = "REFUND_FREIGHT"
            refund("LATE_DELIVERY_FREIGHT", sum(cents(i["freight_value"]) for i in items), order_id)

    else:
        data = await lookup("payment-agent", "get_payments", order_id=order_id)
        captures = [
            payment for payment in (data["payments"] if data else [])
            if payment["status"] == "captured"
        ]
        captured = sum(cents(p["payment_value"]) for p in captures)
        if captured <= 0:
            return finish("NO_CAPTURED_PAYMENT")

        entities["payment_references"] = ids(captures, "payment_reference")

        if order_status != "canceled":
            data = await lookup("order-agent", "get_order_items", order_id=order_id)
            if data is None:
                return finish("ITEM_SOURCE_UNAVAILABLE")
            items = data["items"]
            entities["item_ids"] = ids(items, "item_id")
            entities["seller_ids"] = ids(items, "seller_id")

        if order_status in {"canceled", "unavailable"}:
            policy = await lookup("policy-agent", "get_policy", topic="refund")
            if not policy or not policy.get("canceled_or_unavailable_after_payment"):
                return finish("ORDER_REFUND_POLICY_UNAVAILABLE")

            if order_status == "unavailable":
                for seller_id in entities["seller_ids"]:
                    seller = await lookup("order-agent", "get_seller", seller_id=seller_id)
                    if not seller or seller.get("found") is False:
                        return finish("SELLER_EVIDENCE_UNAVAILABLE")

            issue = f"{order_status}_order_paid"
            party, action = "platform", "REFUND_FULL_CAPTURE"
            refund(issue.upper(), captured, order_id)
        else:
            if not items:
                return finish("ITEM_TOTAL_UNAVAILABLE")
            policy = await lookup("policy-agent", "get_policy", topic="payments")
            if not policy:
                return finish("PAYMENT_POLICY_UNAVAILABLE")

            expected = sum(cents(i["price"]) + cents(i["freight_value"]) for i in items)
            seen = set()
            duplicates = []
            ordered_captures = sorted(
                captures, key=lambda p: p.get("payment_sequential", 0)
            )
            for payment in ordered_captures:
                key = (payment.get("authorization_id"), cents(payment["payment_value"]))
                if key[0] and key in seen:
                    duplicates.append(payment)
                seen.add(key)

            if duplicates and policy.get("duplicate_capture"):
                issue, party, action = "duplicate_charge", "payment_provider", "REFUND_DUPLICATE"
                for payment in duplicates:
                    refund("DUPLICATE_CAPTURE", cents(payment["payment_value"]),
                           payment["payment_reference"])
            elif captured > expected and policy.get("overcharge"):
                issue, party, action = "payment_mismatch", "platform", "REFUND_OVERCHARGE"
                refund("PAYMENT_OVERCHARGE", captured - expected, order_id)
            elif captured == expected and len(captures) > 1 and policy.get("split_payment"):
                issue, party, action = "valid_split_payment", "unknown", "EXPLAIN_SPLIT_PAYMENT"
                status = "no_action"
            else:
                return finish("PAYMENT_ISSUE_UNRESOLVED")

    if (
        (status == "no_action" and refund_lines)
        or len(refund_lines) > 10
        or len(refs) > 30
        or any(len(values) > 20 for values in entities.values())
    ):
        return finish("OUTPUT_VERIFICATION_FAILED")

    result["assessment"] = {
        "primary_issue": issue,
        "case_status": status,
        "confidence": 0.9,
    }
    result["root_cause_analysis"] = {
        "ranked_causes": [{"cause_code": issue.upper(), "rank": 1}],
        "responsible_parties": [{"party_type": party, "party_id": party_id}],
    }
    result["resolution_actions"] = [action]
    return finish()
