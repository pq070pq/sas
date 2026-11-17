from app.sec_edgar import _extract_company_fundamentals


def test_extract_company_facts_reports_latest_financial_metrics():
    payload = {
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": {
                    "units": {"USD": [
                        {"val": 100, "start": "2024-01-01", "end": "2024-12-31", "filed": "2025-02-01", "form": "10-K", "fy": 2024, "fp": "FY"},
                    ]}
                },
                "NetIncomeLoss": {
                    "units": {"USD": [
                        {"val": 15, "start": "2024-01-01", "end": "2024-12-31", "filed": "2025-02-01", "form": "10-K", "fy": 2024, "fp": "FY"},
                    ]}
                },
                "Assets": {
                    "units": {"USD": [
                        {"val": 500, "end": "2024-12-31", "filed": "2025-02-01", "form": "10-K"},
                    ]}
                },
                "Liabilities": {
                    "units": {"USD": [
                        {"val": 300, "end": "2024-12-31", "filed": "2025-02-01", "form": "10-K"},
                    ]}
                },
                "StockholdersEquity": {
                    "units": {"USD": [
                        {"val": 200, "end": "2024-12-31", "filed": "2025-02-01", "form": "10-K"},
                    ]}
                },
            }
        }
    }
    result = _extract_company_fundamentals(payload)
    assert result["available"] is True
    assert result["period_end"] == "2024-12-31"
    assert result["metrics"]["revenue"]["value"] == 100
    assert result["metrics"]["net_income"]["value"] == 15
    assert result["net_margin_pct"] == 15.0
    assert result["liabilities_to_equity"] == 1.5


def test_extract_company_facts_handles_missing_metrics():
    result = _extract_company_fundamentals({"facts": {"us-gaap": {}}})
    assert result["available"] is False
    assert result["metrics"] == {}
