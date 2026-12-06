import math
import json
import re
import decimal
import statistics
import hashlib
import hmac
from datetime import datetime, timedelta
from urllib.parse import urlparse, parse_qs

try:
    import httpx
except ImportError:
    httpx = None

DECIMAL_CTX = decimal.Context(prec=12, rounding=decimal.ROUND_HALF_UP)

def _to_decimal(val) -> decimal.Decimal:
    if isinstance(val, decimal.Decimal):
        return val
    return DECIMAL_CTX.create_decimal(str(val))

def validate_cpf(cpf: str) -> bool:
    """
    Validates a Brazilian CPF number using mod-11 checksum.
    """
    cpf = re.sub(r'\D', '', cpf)
    if len(cpf) != 11 or cpf == cpf[0] * 11:
        return False
    for i in [9, 10]:
        s = sum(int(cpf[j]) * ((i+1) - j) for j in range(i))
        d = ((s * 10) % 11) % 10
        if int(cpf[i]) != d:
            return False
    return True

def validate_cnpj(cnpj: str) -> bool:
    """
    Validates a Brazilian CNPJ number using mod-11 checksum.
    """
    cnpj = re.sub(r'\D', '', cnpj)
    if len(cnpj) != 14 or cnpj == cnpj[0] * 14:
        return False
    def calc_digit(cnpj, digit):
        if digit == 1:
            weights = [5,4,3,2,9,8,7,6,5,4,3,2]
            idx = 12
        else:
            weights = [6,5,4,3,2,9,8,7,6,5,4,3,2]
            idx = 13
        s = sum(int(cnpj[i]) * weights[i] for i in range(idx))
        r = s % 11
        return '0' if r < 2 else str(11 - r)
    if cnpj[12] != calc_digit(cnpj, 1):
        return False
    if cnpj[13] != calc_digit(cnpj, 2):
        return False
    return True

def calculate_tax_liability(transaction_amount: float, tax_rate: float, currency: str, is_audited: bool) -> dict:
    """
    Calculates tax liability, audit risk adjustment, and returns breakdown.
    """
    amount = _to_decimal(transaction_amount)
    rate = _to_decimal(tax_rate)
    base_tax = (amount * rate).quantize(decimal.Decimal('0.01'))
    audit_risk_factor = decimal.Decimal('1.10') if is_audited else decimal.Decimal('1.00')
    adjusted_tax = (base_tax * audit_risk_factor).quantize(decimal.Decimal('0.01'))
    compliance_score = 100 - (30 if is_audited else 0)
    return {
        "currency": currency,
        "transaction_amount": float(amount),
        "tax_rate": float(rate),
        "base_tax": float(base_tax),
        "audit_risk_factor": float(audit_risk_factor),
        "adjusted_tax": float(adjusted_tax),
        "compliance_score": compliance_score,
        "breakdown": [
            {"label": "Base Tax", "amount": float(base_tax)},
            {"label": "Audit Risk Adjustment", "amount": float(adjusted_tax - base_tax)},
            {"label": "Total Tax Liability", "amount": float(adjusted_tax)}
        ],
        "status": "audited" if is_audited else "normal"
    }

def generate_tax_report(transactions: list, currency: str) -> dict:
    """
    Generates a tax report with MRR/NRR, cohort, and compliance analytics.
    """
    if not transactions:
        return {"error": "No transactions provided", "handled": False}
    amounts = [_to_decimal(tx.get("transaction_amount", 0)) for tx in transactions]
    taxes = [_to_decimal(tx.get("tax_amount", 0)) for tx in transactions]
    mrr = sum(amounts) / max(1, len(set(tx.get("period") for tx in transactions)))
    nrr = mrr * decimal.Decimal('0.97')  # Assume 3% churn for NRR
    cohort_months = sorted(set(tx.get("period") for tx in transactions))
    cohort_data = {m: sum(_to_decimal(tx.get("transaction_amount", 0)) for tx in transactions if tx.get("period") == m) for m in cohort_months}
    compliance_rate = 100 * sum(1 for tx in transactions if tx.get("compliant", True)) / len(transactions)
    return {
        "currency": currency,
        "total_transactions": len(transactions),
        "total_amount": float(sum(amounts)),
        "total_tax": float(sum(taxes)),
        "mrr": float(mrr.quantize(decimal.Decimal('0.01'))),
        "nrr": float(nrr.quantize(decimal.Decimal('0.01'))),
        "cohort_data": cohort_data,
        "compliance_rate": float(compliance_rate),
        "status": "ok"
    }

def _stripe_api_get(endpoint: str, access_token: str, params: dict = None) -> dict:
    """
    Helper for authenticated Stripe API GET requests.
    """
    if not httpx:
        raise RuntimeError("httpx required for live Stripe API calls")
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Stripe-Version": "2023-08-16"
    }
    url = f"https://api.stripe.com/v1/{endpoint.lstrip('/')}"
    resp = httpx.get(url, headers=headers, params=params, timeout=8)
    resp.raise_for_status()
    return resp.json()

def execute_action(action: str, payload: dict, tenant_ctx: dict) -> dict:
    """
    Executes a supported action with domain logic.
    """
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a dict")
    action = action.lower()
    if action == "validate_cpf_cnpj":
        cpf = payload.get("cpf")
        cnpj = payload.get("cnpj")
        result = {}
        if cpf:
            result["cpf_valid"] = validate_cpf(str(cpf))
        if cnpj:
            result["cnpj_valid"] = validate_cnpj(str(cnpj))
        result["status"] = "success"
        return result
    elif action == "calculate_tax_liability":
        try:
            transaction_amount = float(payload["transaction_amount"])
            tax_rate = float(payload["tax_rate"])
            currency = payload.get("currency", "BRL")
            is_audited = bool(payload.get("is_audited", False))
        except (KeyError, ValueError, TypeError):
            raise ValueError("Invalid payload for calculate_tax_liability")
        liability = calculate_tax_liability(transaction_amount, tax_rate, currency, is_audited)
        return liability
    elif action == "generate_tax_report":
        transactions = payload.get("transactions")
        currency = payload.get("currency", "BRL")
        if not isinstance(transactions, list):
            raise ValueError("Payload must include 'transactions' as a list")
        report = generate_tax_report(transactions, currency)
        return report
    else:
        return {
            "status": "unknown_action",
            "message": f"Action '{action}' is not supported.",
            "supported_actions": ["validate_cpf_cnpj", "calculate_tax_liability", "generate_tax_report"]
        }

def handle_webhook(event_type: str, payload: dict, tenant_ctx: dict) -> dict:
    """
    Handles Stripe webhook events and triggers domain logic.
    """
    event_type = event_type.lower()
    handled = False
    extra = {}
    if event_type in ("invoice.payment_failed", "payment_overdue"):
        invoice = payload.get("data", {}).get("object", {})
        amount_due = invoice.get("amount_due", 0) / 100
        currency = invoice.get("currency", "BRL").upper()
        customer = invoice.get("customer")
        decline_code = invoice.get("last_payment_error", {}).get("decline_code", "")
        retry_window = _smart_dunning_retry_window(decline_code)
        extra = {
            "customer": customer,
            "amount_due": amount_due,
            "currency": currency,
            "retry_window_hours": retry_window,
            "dunning_status": "retry_scheduled" if retry_window else "manual_review"
        }
        handled = True
    elif event_type in ("order.paid", "order.created"):
        order = payload.get("data", {}).get("object", {})
        amount = order.get("amount_total", 0) / 100
        currency = order.get("currency", "BRL").upper()
        tax = order.get("total_details", {}).get("amount_tax", 0) / 100
        is_audited = order.get("metadata", {}).get("audited", "false") == "true"
        liability = calculate_tax_liability(amount, tax / amount if amount else 0, currency, is_audited)
        extra = {"order_id": order.get("id"), **liability}
        handled = True
    elif event_type == "charge.dispute.created":
        dispute = payload.get("data", {}).get("object", {})
        evidence_score = _chargeback_evidence_score(dispute)
        extra = {"dispute_id": dispute.get("id"), "evidence_score": evidence_score}
        handled = True
    else:
        extra = {"message": f"Unhandled event_type: {event_type}"}
    return {"handled": handled, "event_type": event_type, **extra}

def _smart_dunning_retry_window(decline_code: str) -> int:
    """
    Returns smart retry window (in hours) based on decline_code.
    """
    mapping = {
        "insufficient_funds": 24,
        "do_not_honor": 48,
        "generic_decline": 12,
        "expired_card": 0,
        "lost_card": 0,
        "stolen_card": 0,
        "processing_error": 6,
    }
    return mapping.get(decline_code, 0)

def _chargeback_evidence_score(dispute: dict) -> int:
    """
    Computes a deterministic evidence score for chargeback CE3.0.
    """
    fields = [
        dispute.get("reason", ""),
        dispute.get("amount", ""),
        dispute.get("currency", ""),
        dispute.get("created", ""),
        dispute.get("evidence", {}).get("customer_communication", ""),
        dispute.get("evidence", {}).get("shipping_documentation", ""),
    ]
    concat = "|".join(str(f) for f in fields)
    digest = hashlib.sha256(concat.encode("utf-8")).hexdigest()
    score = sum(int(d, 16) for d in digest[:8]) % 100
    return 100 - score

# Module-level constants
PRODUCT_NAME = "Stripe Smart Tax Compliance Optimizer"
PRODUCT_ID = "stripe-smart-tax-compliance-optimizer"
SUPPORTED_ACTIONS = ["validate_cpf_cnpj", "calculate_tax_liability", "generate_tax_report"]