"""Integración HProxy: cliente real, mock y esquemas."""

from app.integrations.hproxy.client import HProxyClient
from app.integrations.hproxy.mock import MockHProxyClient
from app.integrations.hproxy.schemas import (
    CostReportRow,
    CreditAlreadyApplied,
    CustomerCreditInsufficient,
    HProxyError,
    InsufficientResellerBalance,
    MeInfo,
    PriceList,
    PriceListLine,
    ProductUnavailable,
    ProviderAuthError,
    ProviderBalance,
    ProviderCustomerInfo,
    ProviderOrderResult,
    ProviderPlan,
    ProviderPriceChanged,
    ProviderProduct,
    ProviderQuote,
    RateLimitedError,
    RevokeExceedsCredit,
)

__all__ = [
    "HProxyClient",
    "MockHProxyClient",
    "CostReportRow",
    "CreditAlreadyApplied",
    "CustomerCreditInsufficient",
    "HProxyError",
    "InsufficientResellerBalance",
    "MeInfo",
    "ProductUnavailable",
    "ProviderAuthError",
    "ProviderBalance",
    "ProviderCustomerInfo",
    "ProviderOrderResult",
    "ProviderPlan",
    "ProviderPriceChanged",
    "ProviderProduct",
    "ProviderQuote",
    "RateLimitedError",
    "PriceList",
    "PriceListLine",
    "RevokeExceedsCredit",
]
