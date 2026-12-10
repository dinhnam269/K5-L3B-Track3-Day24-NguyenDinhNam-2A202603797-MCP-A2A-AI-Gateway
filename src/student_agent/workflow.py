from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _classify_intent(message: str) -> str:
    msg = message.lower()
    if "haven't received my refund" in msg or "refund" in msg and ("pending" in msg or "failed" in msg or "canceled" in msg):
        return "refund"
    if any(k in msg for k in (
        "double charge", "charged twice", "same charge", "twice", "more than one charge",
        "several payments", "more than the price", "does not match", "overcharg",
        "duplicate", "amount taken", "wrong with the payment", "extra",
    )):
        return "payment"
    if any(k in msg for k in ("out of stock", "unavailable", "canceled")):
        return "canceled_or_unavailable"
    if any(k in msg for k in (
        "late", "promised", "delayed", "arrived", "package",
        "never received", "never heard", "what happened", "shipping",
    )):
        return "delivery"
    if "refund" in msg or "money is still gone" in msg:
        return "refund"
    return "general"


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Multi-agent coordinator + specialist workflow for Day 24 L3A/L3B."""
    cid = case["case_id"]
    order_ids = case.get("referenced_order_ids") or []
    order_id = order_ids[0] if order_ids else None
    msg = case.get("customer_message", "")
    intent = _classify_intent(msg)

    cited_refs: list[str] = []

    def cite(evidence: dict[str, Any]) -> str:
        ref = evidence["evidence_ref"]
        if ref not in cited_refs:
            cited_refs.append(ref)
        return ref

    def assign(agent: str, code: str) -> None:
        trace.emit(
            case_id=cid,
            event_type="task_assigned",
            actor="coordinator",
            target=agent,
            decision_code=code,
        )

    def consumed(agent: str, tool: str, evidence: dict[str, Any]) -> str:
        ref = cite(evidence)
        trace.emit(
            case_id=cid,
            event_type="tool_result_consumed",
            actor=agent,
            tool_name=tool,
            evidence_refs=[ref],
        )
        return ref

    def handoff(agent: str, code: str) -> None:
        trace.emit(
            case_id=cid,
            event_type="handoff",
            actor=agent,
            target="coordinator",
            decision_code=code,
        )

    def policy_decided(code: str, ref: str) -> None:
        trace.emit(
            case_id=cid,
            event_type="policy_decided",
            actor="policy-agent",
            decision_code=code,
            evidence_refs=[ref],
        )

    # Default entity tracking
    affected_orders: list[str] = [order_id] if order_id else []
    affected_items: list[str] = []
    affected_sellers: list[str] = []
    affected_payments: list[str] = []
    affected_shipments: list[str] = []
    data_conflicts: list[dict[str, Any]] = []

    if not order_id:
        output = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            order_ids=[],
            item_ids=[],
            seller_ids=[],
            payment_references=[],
            shipment_ids=[],
            cause_code="MISSING_ORDER_ID",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=[],
            data_conflicts=[],
            refund_brl=0.0,
            refund_lines=[],
            actions=["REQUEST_ORDER_ID"],
        )
        return _verify_and_finalize(trace, cid, output, cited_refs)

    # 1. Order Agent: fetch order
    assign("order-agent", "LOOKUP_ORDER")
    order_ev = await gateway.call("get_order", case_id=cid, order_id=order_id)
    consumed("order-agent", "get_order", order_ev)
    order_data = order_ev["data"]

    if not order_data.get("found", True):
        handoff("order-agent", "ORDER_NOT_FOUND")
        output = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.9,
            order_ids=affected_orders,
            item_ids=[],
            seller_ids=[],
            payment_references=[],
            shipment_ids=[],
            cause_code="ORDER_NOT_FOUND",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=cited_refs,
            data_conflicts=[],
            refund_brl=0.0,
            refund_lines=[],
            actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return _verify_and_finalize(trace, cid, output, cited_refs)

    order_status = order_data.get("order_status", "")
    handoff("order-agent", "ORDER_FOUND")

    # Initialize decision fields
    primary_issue = "insufficient_evidence"
    case_status = "needs_investigation"
    confidence = 0.5
    cause_code = "NEEDS_INVESTIGATION"
    responsible_parties: list[dict[str, Any]] = [{"party_type": "unknown", "party_id": None}]
    refund_brl = 0.0
    refund_lines: list[dict[str, Any]] = []
    actions: list[str] = ["ESCALATE_TO_MANUAL_REVIEW"]

    # Route based on order_status and intent
    if order_status in ("canceled", "unavailable") or intent == "canceled_or_unavailable":
        if order_status == "unavailable":
            # Fetch items (and seller if items non-empty)
            assign("order-agent", "LOOKUP_ITEMS")
            items_ev = await gateway.call("get_order_items", case_id=cid, order_id=order_id)
            consumed("order-agent", "get_order_items", items_ev)
            items = items_ev["data"].get("items", [])
            for it in items:
                if it.get("item_id"):
                    affected_items.append(it["item_id"])
                if it.get("seller_id") and it["seller_id"] not in affected_sellers:
                    affected_sellers.append(it["seller_id"])
            if affected_sellers:
                seller_ev = await gateway.call("get_seller", case_id=cid, seller_id=affected_sellers[0])
                consumed("order-agent", "get_seller", seller_ev)
            handoff("order-agent", "ITEMS_CHECKED")

        # Check refunds and payments
        assign("refund-agent", "CHECK_REFUNDS")
        refunds_ev = await gateway.call("get_refunds", case_id=cid, order_id=order_id)
        consumed("refund-agent", "get_refunds", refunds_ev)
        refunds = refunds_ev["data"].get("refunds", [])
        handoff("refund-agent", "REFUNDS_CHECKED")

        if refunds:
            ref_obj = refunds[0]
            ref_status = ref_obj.get("status", "")
            ref_amount = round(float(ref_obj.get("amount", 0.0)), 2)
            ref_id = ref_obj.get("refund_id")
            pay_ref = ref_obj.get("payment_reference")
            if pay_ref and pay_ref not in affected_payments:
                affected_payments.append(pay_ref)

            assign("policy-agent", "CHECK_REFUND_SLA_POLICY")
            pol_ev = await gateway.call("get_policy", case_id=cid, topic="refund_sla")
            pol_ref = consumed("policy-agent", "get_policy", pol_ev)
            if ref_status == "failed":
                policy_decided("POLICY_REFUND_FAILED", pol_ref)
                handoff("policy-agent", "POLICY_APPLIED")
                primary_issue = "refund_failed"
                case_status = "action_required"
                confidence = 0.95
                cause_code = "REFUND_FAILED_PAYMENT_PROVIDER"
                responsible_parties = [{"party_type": "payment_provider", "party_id": None}]
                refund_brl = ref_amount
                refund_lines = [{"reason_code": "REFUND_REISSUE", "amount_brl": ref_amount, "entity_id": ref_id or order_id}]
                actions = ["REISSUE_REFUND"]
            elif ref_status == "pending":
                policy_decided("POLICY_REFUND_PENDING_WITHIN_SLA", pol_ref)
                handoff("policy-agent", "POLICY_APPLIED")
                primary_issue = "refund_pending"
                case_status = "no_action"
                confidence = 0.95
                cause_code = "REFUND_PENDING_WITHIN_SLA"
                responsible_parties = [{"party_type": "platform", "party_id": None}]
                refund_brl = 0.0
                refund_lines = []
                actions = ["INFORM_CUSTOMER_REFUND_SLA"]
            else:
                handoff("policy-agent", "POLICY_APPLIED")
                primary_issue = "unsupported_claim"
                case_status = "no_action"
                confidence = 0.85
                cause_code = "REFUND_ALREADY_PROCESSED"
                responsible_parties = [{"party_type": "customer", "party_id": None}]
                refund_brl = 0.0
                refund_lines = []
                actions = ["CLOSE_NO_ACTION"]
        else:
            assign("payment-agent", "CHECK_PAYMENTS")
            pay_ev = await gateway.call("get_payments", case_id=cid, order_id=order_id)
            consumed("payment-agent", "get_payments", pay_ev)
            payments = pay_ev["data"].get("payments", [])
            captured = [p for p in payments if p.get("status") == "captured"]
            for p in payments:
                if p.get("payment_reference") and p["payment_reference"] not in affected_payments:
                    affected_payments.append(p["payment_reference"])
            handoff("payment-agent", "PAYMENTS_CHECKED")

            captured_total = round(sum(float(p.get("payment_value", 0.0)) for p in captured), 2)
            if captured_total > 0 and order_status in ("canceled", "unavailable"):
                assign("policy-agent", "CHECK_REFUND_POLICY")
                pol_ev = await gateway.call("get_policy", case_id=cid, topic="refund")
                pol_ref = consumed("policy-agent", "get_policy", pol_ev)
                policy_decided("POLICY_REFUND_CANCELED_OR_UNAVAILABLE", pol_ref)
                handoff("policy-agent", "POLICY_APPLIED")

                if order_status == "canceled":
                    primary_issue = "canceled_order_paid"
                    cause_code = "CANCELED_ORDER_CAPTURED"
                    responsible_parties = [{"party_type": "platform", "party_id": None}]
                else:
                    primary_issue = "unavailable_order_paid"
                    cause_code = "UNAVAILABLE_ORDER_CAPTURED"
                    if affected_sellers:
                        responsible_parties = [{"party_type": "seller", "party_id": affected_sellers[0]}]
                    else:
                        responsible_parties = [{"party_type": "platform", "party_id": None}]
                case_status = "action_required"
                confidence = 0.95
                refund_brl = captured_total
                refund_lines = [{"reason_code": "FULL_ORDER_REFUND", "amount_brl": captured_total, "entity_id": order_id}]
                actions = ["ISSUE_FULL_REFUND"]
            else:
                primary_issue = "unsupported_claim"
                case_status = "no_action"
                confidence = 0.9
                cause_code = "NO_CAPTURED_PAYMENT"
                responsible_parties = [{"party_type": "customer", "party_id": None}]
                refund_brl = 0.0
                refund_lines = []
                actions = ["CLOSE_NO_ACTION"]

    elif intent == "refund":
        assign("refund-agent", "CHECK_REFUNDS")
        refunds_ev = await gateway.call("get_refunds", case_id=cid, order_id=order_id)
        consumed("refund-agent", "get_refunds", refunds_ev)
        refunds = refunds_ev["data"].get("refunds", [])
        handoff("refund-agent", "REFUNDS_CHECKED")

        if refunds:
            ref_obj = refunds[0]
            ref_status = ref_obj.get("status", "")
            ref_amount = round(float(ref_obj.get("amount", 0.0)), 2)
            ref_id = ref_obj.get("refund_id")
            pay_ref = ref_obj.get("payment_reference")
            if pay_ref and pay_ref not in affected_payments:
                affected_payments.append(pay_ref)

            assign("policy-agent", "CHECK_REFUND_SLA_POLICY")
            pol_ev = await gateway.call("get_policy", case_id=cid, topic="refund_sla")
            pol_ref = consumed("policy-agent", "get_policy", pol_ev)
            if ref_status == "failed":
                policy_decided("POLICY_REFUND_FAILED", pol_ref)
                handoff("policy-agent", "POLICY_APPLIED")
                primary_issue = "refund_failed"
                case_status = "action_required"
                confidence = 0.95
                cause_code = "REFUND_FAILED_PAYMENT_PROVIDER"
                responsible_parties = [{"party_type": "payment_provider", "party_id": None}]
                refund_brl = ref_amount
                refund_lines = [{"reason_code": "REFUND_REISSUE", "amount_brl": ref_amount, "entity_id": ref_id or order_id}]
                actions = ["REISSUE_REFUND"]
            elif ref_status == "pending":
                policy_decided("POLICY_REFUND_PENDING_WITHIN_SLA", pol_ref)
                handoff("policy-agent", "POLICY_APPLIED")
                primary_issue = "refund_pending"
                case_status = "no_action"
                confidence = 0.95
                cause_code = "REFUND_PENDING_WITHIN_SLA"
                responsible_parties = [{"party_type": "platform", "party_id": None}]
                refund_brl = 0.0
                refund_lines = []
                actions = ["INFORM_CUSTOMER_REFUND_SLA"]
            else:
                handoff("policy-agent", "POLICY_APPLIED")
                primary_issue = "unsupported_claim"
                case_status = "no_action"
                confidence = 0.85
                cause_code = "REFUND_ALREADY_COMPLETED"
                responsible_parties = [{"party_type": "customer", "party_id": None}]
                refund_brl = 0.0
                refund_lines = []
                actions = ["CLOSE_NO_ACTION"]
        else:
            # No refunds on a non-canceled order
            assign("payment-agent", "CHECK_PAYMENTS")
            pay_ev = await gateway.call("get_payments", case_id=cid, order_id=order_id)
            consumed("payment-agent", "get_payments", pay_ev)
            payments = pay_ev["data"].get("payments", [])
            for p in payments:
                if p.get("payment_reference") and p["payment_reference"] not in affected_payments:
                    affected_payments.append(p["payment_reference"])
            handoff("payment-agent", "PAYMENTS_CHECKED")
            primary_issue = "unsupported_claim"
            case_status = "no_action"
            confidence = 0.85
            cause_code = "NO_REFUND_RECORD_FOUND"
            responsible_parties = [{"party_type": "customer", "party_id": None}]
            refund_brl = 0.0
            refund_lines = []
            actions = ["CLOSE_NO_ACTION"]

    elif intent == "payment":
        assign("order-agent", "LOOKUP_ITEMS")
        items_ev = await gateway.call("get_order_items", case_id=cid, order_id=order_id)
        consumed("order-agent", "get_order_items", items_ev)
        items = items_ev["data"].get("items", [])
        for it in items:
            if it.get("item_id"):
                affected_items.append(it["item_id"])
            if it.get("seller_id") and it["seller_id"] not in affected_sellers:
                affected_sellers.append(it["seller_id"])
        handoff("order-agent", "ITEMS_CHECKED")

        assign("payment-agent", "CHECK_PAYMENTS")
        pay_ev = await gateway.call("get_payments", case_id=cid, order_id=order_id)
        consumed("payment-agent", "get_payments", pay_ev)
        payments = pay_ev["data"].get("payments", [])
        for p in payments:
            if p.get("payment_reference") and p["payment_reference"] not in affected_payments:
                affected_payments.append(p["payment_reference"])
        handoff("payment-agent", "PAYMENTS_CHECKED")

        assign("policy-agent", "CHECK_PAYMENTS_POLICY")
        pol_ev = await gateway.call("get_policy", case_id=cid, topic="payments")
        pol_ref = consumed("policy-agent", "get_policy", pol_ev)

        expected_total = round(sum(float(it.get("price", 0.0)) + float(it.get("freight_value", 0.0)) for it in items), 2)
        captured = [p for p in payments if p.get("status") == "captured"]
        captured_total = round(sum(float(p.get("payment_value", 0.0)) for p in captured), 2)

        # Detect duplicate capture: same authorization_id and same payment_value
        seen_auth: dict[tuple[str, float], dict[str, Any]] = {}
        dup_payment: dict[str, Any] | None = None
        for p in captured:
            key = (str(p.get("authorization_id", "")), round(float(p.get("payment_value", 0.0)), 2))
            if key[0] and key in seen_auth:
                dup_payment = p
                break
            seen_auth[key] = p

        if dup_payment is not None:
            policy_decided("POLICY_DUPLICATE_CAPTURE", pol_ref)
            handoff("policy-agent", "POLICY_APPLIED")
            dup_amt = round(float(dup_payment.get("payment_value", 0.0)), 2)
            primary_issue = "duplicate_charge"
            case_status = "action_required"
            confidence = 0.95
            cause_code = "DUPLICATE_CAPTURE_SAME_AUTH"
            responsible_parties = [{"party_type": "payment_provider", "party_id": None}]
            refund_brl = dup_amt
            refund_lines = [{"reason_code": "DUPLICATE_CAPTURE_REFUND", "amount_brl": dup_amt, "entity_id": dup_payment.get("payment_reference") or order_id}]
            actions = ["REFUND_DUPLICATE_CHARGE"]
        elif captured_total > expected_total + 0.01:
            policy_decided("POLICY_PAYMENT_OVERCHARGE", pol_ref)
            handoff("policy-agent", "POLICY_APPLIED")
            overcharge = round(captured_total - expected_total, 2)
            primary_issue = "payment_mismatch"
            case_status = "action_required"
            confidence = 0.95
            cause_code = "PAYMENT_OVERCHARGE"
            responsible_parties = [{"party_type": "platform", "party_id": None}]
            refund_brl = overcharge
            refund_lines = [{"reason_code": "OVERCHARGE_REFUND", "amount_brl": overcharge, "entity_id": order_id}]
            actions = ["REFUND_OVERCHARGE"]
        elif len(captured) > 1 and abs(captured_total - expected_total) <= 0.01:
            policy_decided("POLICY_VALID_SPLIT_PAYMENT", pol_ref)
            handoff("policy-agent", "POLICY_APPLIED")
            primary_issue = "valid_split_payment"
            case_status = "no_action"
            confidence = 0.95
            cause_code = "VALID_SPLIT_PAYMENT"
            responsible_parties = [{"party_type": "customer", "party_id": None}]
            refund_brl = 0.0
            refund_lines = []
            actions = ["EXPLAIN_SPLIT_PAYMENT"]
        else:
            policy_decided("POLICY_NO_PAYMENT_ERROR", pol_ref)
            handoff("policy-agent", "POLICY_APPLIED")
            primary_issue = "unsupported_claim"
            case_status = "no_action"
            confidence = 0.9
            cause_code = "PAYMENT_MATCHES_ORDER_TOTAL"
            responsible_parties = [{"party_type": "customer", "party_id": None}]
            refund_brl = 0.0
            refund_lines = []
            actions = ["CLOSE_NO_ACTION"]

    else:
        # Delivery / general investigation
        assign("order-agent", "LOOKUP_ITEMS")
        items_ev = await gateway.call("get_order_items", case_id=cid, order_id=order_id)
        consumed("order-agent", "get_order_items", items_ev)
        items = items_ev["data"].get("items", [])
        for it in items:
            if it.get("item_id"):
                affected_items.append(it["item_id"])
            if it.get("seller_id") and it["seller_id"] not in affected_sellers:
                affected_sellers.append(it["seller_id"])
        handoff("order-agent", "ITEMS_CHECKED")

        assign("shipment-agent", "CHECK_SHIPMENT")
        ship_ev = await gateway.call("get_shipment", case_id=cid, order_id=order_id)
        consumed("shipment-agent", "get_shipment", ship_ev)
        ship_data = ship_ev["data"]
        if ship_data.get("shipment_id"):
            affected_shipments.append(ship_data["shipment_id"])

        if not ship_data.get("found", True):
            handoff("shipment-agent", "SHIPMENT_NOT_FOUND")
            # Check payments/refunds just in case? Or insufficient_evidence if not found
            primary_issue = "insufficient_evidence"
            case_status = "needs_investigation"
            confidence = 0.8
            cause_code = "SHIPMENT_NOT_FOUND"
            responsible_parties = [{"party_type": "unknown", "party_id": None}]
            refund_brl = 0.0
            refund_lines = []
            actions = ["ESCALATE_TO_MANUAL_REVIEW"]
        else:
            handoff("shipment-agent", "SHIPMENT_FOUND")
            # Check for source conflicts between order and shipment
            ord_deliv = order_data.get("order_delivered_customer_date")
            shp_deliv = ship_data.get("delivered_at")
            if ord_deliv and shp_deliv and ord_deliv != shp_deliv:
                assign("policy-agent", "RESOLVE_DATA_CONFLICT")
                ds_ev = await gateway.call("get_policy", case_id=cid, topic="data_sources")
                ds_ref = consumed("policy-agent", "get_policy", ds_ev)
                policy_decided("POLICY_DATA_SOURCE_SHIPMENT_AUTHORITATIVE", ds_ref)
                handoff("policy-agent", "CONFLICT_RESOLVED")
                data_conflicts.append({
                    "field": "delivered_at",
                    "sources": ["order", "shipment"],
                    "selected_source": "shipment",
                    "resolution_code": "SHIPMENT_AUTHORITATIVE",
                })

            auth_delivered = _parse_dt(shp_deliv or ord_deliv)
            est_dt = _parse_dt(ship_data.get("estimated_delivery_date") or order_data.get("order_estimated_delivery_date"))

            if auth_delivered is None or est_dt is None:
                primary_issue = "insufficient_evidence"
                case_status = "needs_investigation"
                confidence = 0.75
                cause_code = "MISSING_DELIVERY_DATES"
                responsible_parties = [{"party_type": "unknown", "party_id": None}]
                refund_brl = 0.0
                refund_lines = []
                actions = ["ESCALATE_TO_MANUAL_REVIEW"]
            else:
                assign("policy-agent", "CHECK_LATE_DELIVERY_POLICY")
                pol_ev = await gateway.call("get_policy", case_id=cid, topic="late_delivery")
                pol_ref = consumed("policy-agent", "get_policy", pol_ev)

                is_late = auth_delivered.date() > est_dt.date()
                if not is_late:
                    policy_decided("POLICY_DELIVERED_ON_TIME", pol_ref)
                    handoff("policy-agent", "POLICY_APPLIED")
                    primary_issue = "unsupported_claim"
                    case_status = "no_action"
                    confidence = 0.95
                    cause_code = "DELIVERED_ON_OR_BEFORE_ESTIMATE"
                    responsible_parties = [{"party_type": "customer", "party_id": None}]
                    refund_brl = 0.0
                    refund_lines = []
                    actions = ["CLOSE_NO_ACTION"]
                else:
                    handed_dt = _parse_dt(ship_data.get("handed_to_carrier_at") or order_data.get("order_delivered_carrier_date"))
                    limit_dts = [_parse_dt(it.get("shipping_limit_date")) for it in items if it.get("shipping_limit_date")]
                    max_limit_dt = max(limit_dts) if limit_dts else _parse_dt(ship_data.get("shipping_limit_date"))
                    freight_total = round(sum(float(it.get("freight_value", 0.0)) for it in items), 2)

                    if handed_dt and max_limit_dt and handed_dt > max_limit_dt:
                        policy_decided("POLICY_LATE_DELIVERY_SELLER", pol_ref)
                        handoff("policy-agent", "POLICY_APPLIED")
                        primary_issue = "late_delivery_seller"
                        cause_code = "SELLER_LATE_HANDOVER"
                        seller_id = affected_sellers[0] if affected_sellers else None
                        responsible_parties = [{"party_type": "seller", "party_id": seller_id}]
                    else:
                        policy_decided("POLICY_LATE_DELIVERY_LOGISTICS", pol_ref)
                        handoff("policy-agent", "POLICY_APPLIED")
                        primary_issue = "late_delivery_logistics"
                        cause_code = "LOGISTICS_TRANSIT_DELAY"
                        carrier_id = ship_data.get("carrier_id")
                        responsible_parties = [{"party_type": "logistics_provider", "party_id": carrier_id}]

                    case_status = "action_required"
                    confidence = 0.95
                    refund_brl = freight_total
                    refund_lines = [{"reason_code": "LATE_DELIVERY_FREIGHT_REFUND", "amount_brl": freight_total, "entity_id": order_id}]
                    actions = ["REFUND_SHIPPING_FEE"]

    output = _build_output(
        case_id=cid,
        primary_issue=primary_issue,
        case_status=case_status,
        confidence=confidence,
        order_ids=affected_orders,
        item_ids=affected_items,
        seller_ids=affected_sellers,
        payment_references=affected_payments,
        shipment_ids=affected_shipments,
        cause_code=cause_code,
        responsible_parties=responsible_parties,
        evidence_refs=cited_refs,
        data_conflicts=data_conflicts,
        refund_brl=refund_brl,
        refund_lines=refund_lines,
        actions=actions,
    )
    return _verify_and_finalize(trace, cid, output, cited_refs)


def _build_output(
    *,
    case_id: str,
    primary_issue: str,
    case_status: str,
    confidence: float,
    order_ids: list[str],
    item_ids: list[str],
    seller_ids: list[str],
    payment_references: list[str],
    shipment_ids: list[str],
    cause_code: str,
    responsible_parties: list[dict[str, Any]],
    evidence_refs: list[str],
    data_conflicts: list[dict[str, Any]],
    refund_brl: float,
    refund_lines: list[dict[str, Any]],
    actions: list[str],
) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": case_id,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": case_status,
            "confidence": round(max(0.0, min(1.0, confidence)), 2),
        },
        "affected_entities": {
            "order_ids": list(dict.fromkeys(order_ids))[:20],
            "item_ids": list(dict.fromkeys(item_ids))[:20],
            "seller_ids": list(dict.fromkeys(seller_ids))[:20],
            "payment_references": list(dict.fromkeys(payment_references))[:20],
            "shipment_ids": list(dict.fromkeys(shipment_ids))[:20],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": cause_code, "rank": 1}],
            "responsible_parties": responsible_parties[:5],
        },
        "evidence_refs": list(dict.fromkeys(evidence_refs))[:30],
        "data_conflicts": data_conflicts[:5],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": round(refund_brl, 2),
            "refund_lines": refund_lines[:10],
        },
        "resolution_actions": list(dict.fromkeys(actions))[:8],
    }


def _verify_and_finalize(
    trace: TraceWriter, cid: str, output: dict[str, Any], valid_refs: list[str]
) -> dict[str, Any]:
    """Verifier agent checks invariants before emitting verification_completed."""
    issues: list[str] = []
    fin = output["financial_resolution"]
    lines_sum = round(sum(float(line["amount_brl"]) for line in fin["refund_lines"]), 2)
    if round(float(fin["recommended_refund_brl"]), 2) != lines_sum:
        issues.append("REFUND_TOTAL_MISMATCH")

    status = output["assessment"]["case_status"]
    if status == "no_action" and fin["recommended_refund_brl"] > 0:
        issues.append("NO_ACTION_WITH_REFUND")
    if status == "action_required" and not output["resolution_actions"]:
        issues.append("ACTION_REQUIRED_WITHOUT_ACTIONS")

    valid_set = set(valid_refs)
    if any(ref not in valid_set for ref in output["evidence_refs"]):
        issues.append("UNOWNED_EVIDENCE_REF")

    if output["assessment"]["primary_issue"] == "insufficient_evidence":
        if fin["recommended_refund_brl"] > 0:
            fin["recommended_refund_brl"] = 0.0
            fin["refund_lines"] = []
            issues.append("INSUFFICIENT_EVIDENCE_HAD_REFUND")
        output["assessment"]["confidence"] = min(output["assessment"]["confidence"], 0.4)

    if issues:
        output["assessment"]["case_status"] = "needs_investigation"
        output["assessment"]["confidence"] = min(output["assessment"]["confidence"], 0.4)
        decision = "DOWNGRADED_" + "_".join(issues)[:60]
    else:
        decision = "PASS"

    trace.emit(
        case_id=cid,
        event_type="verification_completed",
        actor="verifier",
        decision_code=decision,
        evidence_refs=output["evidence_refs"][:20],
    )
    return output
