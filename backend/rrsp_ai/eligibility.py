from __future__ import annotations
from dataclasses import dataclass
from datetime import date
from .models import Instrument

FINANCE_CANADA_URL = "https://www.canada.ca/en/department-finance/services/designated-stock-exchanges.html"
CRA_FOLIO_URL = "https://www.canada.ca/en/revenue-agency/services/tax/technical-information/income-tax/income-tax-folios-index/series-3-property-investments-savings-plans/series-3-property-investments-savings-plan-folio-10-registered-plans-individuals/income-tax-folio-s3-f10-c1-qualified-investments-rrsps-resps-rrifs-rdsps-tfsas.html"

# Explicitly bounded to exchanges requested by the user; list should be refreshed
# against Finance Canada before a production release.
DESIGNATED = {"TSX", "TSXV", "NYSE", "NASDAQ"}
ALLOWED_SECURITY_TYPES = {"COMMON STOCK", "ETF"}

@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    reason: str
    evidence_url: str
    reviewed_on: str
    broker_status: str


def check_rrsp_eligibility(instrument: Instrument, require_broker_approval: bool = False) -> Eligibility:
    exchange = instrument.exchange.upper().strip()
    stype = instrument.security_type.upper().strip()
    reviewed = date.today().isoformat()
    if instrument.is_otc or exchange in {"OTC", "OTCQX", "OTCQB", "PINK"}:
        if instrument.qualified_verified and instrument.broker_approved is True:
            return Eligibility(True, "OTC exception: independently verified qualified and broker-approved", CRA_FOLIO_URL, reviewed, "approved")
        return Eligibility(False, "OTC excluded: missing independent qualification and broker approval", CRA_FOLIO_URL, reviewed, "unverified")
    if exchange not in DESIGNATED:
        return Eligibility(False, f"Exchange {exchange or 'unknown'} is not on the configured designated-exchange allowlist", FINANCE_CANADA_URL, reviewed, "unverified")
    if exchange == "TSXV" and instrument.listing_tier not in (1, 2):
        return Eligibility(False, "TSX Venture listing tier is unknown or not Tier 1/2", FINANCE_CANADA_URL, reviewed, "unverified")
    if not instrument.full_listing:
        return Eligibility(False, "Conditional/incomplete listing is not treated as qualified", CRA_FOLIO_URL, reviewed, "unverified")
    if stype not in ALLOWED_SECURITY_TYPES:
        return Eligibility(False, f"Instrument type {stype or 'unknown'} is outside the approved common-stock/unlevered-ETF universe", CRA_FOLIO_URL, reviewed, "unverified")
    if instrument.is_leveraged:
        return Eligibility(False, "Leveraged/inverse instrument excluded", CRA_FOLIO_URL, reviewed, "unverified")
    if not instrument.qualified_verified:
        return Eligibility(False, "Per-security qualification evidence is missing", CRA_FOLIO_URL, reviewed, "unverified")
    if require_broker_approval and instrument.broker_approved is not True:
        return Eligibility(False, "Broker has not confirmed this security for the RRSP", FINANCE_CANADA_URL, reviewed, "unverified")
    broker_status = "approved" if instrument.broker_approved is True else "not checked; paper research only"
    return Eligibility(True, "Listed common share/ETF on a configured designated exchange; verify account-level broker acceptance", FINANCE_CANADA_URL, reviewed, broker_status)
