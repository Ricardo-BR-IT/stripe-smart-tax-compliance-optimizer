import pytest
from handler import execute_action, handle_webhook

def test_validate_cpf_cnpj_primary_action():
    payload = {
        "cpf": "12345678909",  # valid CPF
        "cnpj": "12345678000195",  # valid CNPJ
        "transaction_amount": 1000,
        "currency": "BRL",
        "tax_rate": 0.18,
        "is_audited": True
    }
    tenant_ctx = {}
    result = execute_action("validate_cpf_cnpj", payload, tenant_ctx)
    assert isinstance(result, dict)
    assert result["cpf_valid"] is True
    assert result["cnpj_valid"] is True
    assert result["status"] == "success"
    # No extra keys
    assert set(result.keys()) == {"cpf_valid", "cnpj_valid", "status"}

def test_calculate_tax_liability_and_generate_tax_report_edge_cases():
    # Edge case: high value, audited, non-BRL currency, and high tax rate
    payload = {
        "transaction_amount": 9999999.99,
        "tax_rate": 0.3333,
        "currency": "USD",
        "is_audited": True
    }
    tenant_ctx = {}
    result = execute_action("calculate_tax_liability", payload, tenant_ctx)
    assert result["currency"] == "USD"
    assert result["transaction_amount"] == pytest.approx(9999999.99)
    assert result["tax_rate"] == pytest.approx(0.3333)
    # Base tax = 9999999.99 * 0.3333 = 3332999.996667 -> rounded to 3333000.00
    assert result["base_tax"] == pytest.approx(3333000.00)
    # Audit risk factor = 1.10, adjusted_tax = 3666300.00
    assert result["audit_risk_factor"] == pytest.approx(1.10)
    assert result["adjusted_tax"] == pytest.approx(3666300.00)
    assert result["compliance_score"] == 70
    assert result["status"] == "audited"
    assert result["breakdown"] == [
        {"label": "Base Tax", "amount": pytest.approx(3333000.00)},
        {"label": "Audit Risk Adjustment", "amount": pytest.approx(333300.00)},
        {"label": "Total Tax Liability", "amount": pytest.approx(3666300.00)},
    ]

    # Edge case for generate_tax_report: multiple periods, some non-compliant
    transactions = [
        {"transaction_amount": 1000, "tax_amount": 180, "period": "2024-01", "compliant": True},
        {"transaction_amount": 2000, "tax_amount": 360, "period": "2024-01", "compliant": False},
        {"transaction_amount": 3000, "tax_amount": 540, "period": "2024-02", "compliant": True},
        {"transaction_amount": 4000, "tax_amount": 720, "period": "2024-02", "compliant": True},
    ]
    payload2 = {"transactions": transactions, "currency": "EUR"}
    report = execute_action("generate_tax_report", payload2, tenant_ctx)
    assert report["currency"] == "EUR"
    assert report["total_transactions"] == 4
    assert report["total_amount"] == pytest.approx(10000)
    assert report["total_tax"] == pytest.approx(180 + 360 + 540 + 720)
    # MRR: 10000 / 2 = 5000.00, NRR: 5000 * 0.97 = 4850.00
    assert report["mrr"] == pytest.approx(5000.00)
    assert report["nrr"] == pytest.approx(4850.00)
    # Cohort data
    assert report["cohort_data"] == {
        "2024-01": pytest.approx(3000),
        "2024-02": pytest.approx(7000)
    }
    # Compliance rate: 3/4 = 75.0
    assert report["compliance_rate"] == pytest.approx(75.0)
    assert report["status"] == "ok"

def test_handle_webhook_invoice_payment_failed():
    # Simulate Stripe invoice.payment_failed event
    payload = {
        "data": {
            "object": {
                "amount_due": 12345,  # in cents
                "currency": "usd",
                "customer": "cus_123abc",
                "last_payment_error": {"decline_code": "insufficient_funds"}
            }
        }
    }
    tenant_ctx = {}
    result = handle_webhook("invoice.payment_failed", payload, tenant_ctx)
    assert result["handled"] is True
    assert result["event_type"] == "invoice.payment_failed"
    assert result["customer"] == "cus_123abc"
    assert result["amount_due"] == pytest.approx(123.45)
    assert result["currency"] == "USD"
    assert result["retry_window_hours"] == 24
    assert result["dunning_status"] == "retry_scheduled"

def test_boundary_and_invalid_values():
    tenant_ctx = {}

    # Boundary: zero transaction amount, zero tax rate
    payload = {
        "transaction_amount": 0,
        "tax_rate": 0,
        "currency": "BRL",
        "is_audited": False
    }
    result = execute_action("calculate_tax_liability", payload, tenant_ctx)
    assert result["base_tax"] == pytest.approx(0.00)
    assert result["adjusted_tax"] == pytest.approx(0.00)
    assert result["audit_risk_factor"] == pytest.approx(1.00)
    assert result["compliance_score"] == 100
    assert result["status"] == "normal"
    assert result["breakdown"][-1]["amount"] == pytest.approx(0.00)

    # Invalid: missing payload keys for calculate_tax_liability
    with pytest.raises(ValueError):
        execute_action("calculate_tax_liability", {"foo": 1}, tenant_ctx)

    # Invalid: payload is not a dict
    with pytest.raises(ValueError):
        execute_action("validate_cpf_cnpj", "notadict", tenant_ctx)

    # Invalid: generate_tax_report with missing transactions
    with pytest.raises(ValueError):
        execute_action("generate_tax_report", {"currency": "BRL"}, tenant_ctx)

    # generate_tax_report with empty transactions list
    result = execute_action("generate_tax_report", {"transactions": [], "currency": "BRL"}, tenant_ctx)
    assert result["error"] == "No transactions provided"
    assert result["handled"] is False

    # handle_webhook with unknown event_type
    result = handle_webhook("unknown.event", {}, tenant_ctx)
    assert result["handled"] is False
    assert result["event_type"] == "unknown.event"
    assert "Unhandled event_type" in result["message"]