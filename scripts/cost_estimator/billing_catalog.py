"""
Fetch Cloud Run pricing from the Google Cloud Billing Catalog API.
"""

from typing import Dict, Optional
from google.cloud import billing_v1
from google.api_core import exceptions
import sys


class BillingCatalogError(RuntimeError):
    """Live pricing could not be read from the Billing Catalog API."""


class BillingCatalogClient:
    """Client to fetch pricing information from Google Cloud Billing Catalog API."""

    # The catalog is keyed by service ID (services/XXXX-XXXX-XXXX), not by the API's DNS name.
    # The ID is looked up by display name at run time; this value is only a last-resort default.
    CLOUD_RUN_DISPLAY_NAME = "Cloud Run"
    CLOUD_RUN_SERVICE_ID_DEFAULT = "services/152E-C115-5142"

    # Fallback pricing. Used ONLY when the caller asks for it explicitly.
    # Approximate; the CPU and memory values are the Services rates, not the Jobs rates.
    FALLBACK_PRICING = {
        'cpu_per_vcpu_second': 0.00002400,
        'memory_per_gib_second': 0.00000250,
        'requests_per_million': 0.40,
        'currency': 'USD'
    }

    def __init__(self):
        """Initialize the billing catalog client."""
        self.client = billing_v1.CloudCatalogClient()

    def _resolve_service_name(self) -> str:
        """Find the catalog service name (services/<id>) for Cloud Run by display name."""
        for service in self.client.list_services():
            if service.display_name == self.CLOUD_RUN_DISPLAY_NAME:
                return service.name
        return self.CLOUD_RUN_SERVICE_ID_DEFAULT

    def get_cloud_run_pricing(self, region: str = "us-central1", use_fallback: bool = False) -> Dict[str, float]:
        """
        Fetch Cloud Run *Jobs* pricing for CPU and memory from the live catalog.

        Args:
            region: GCP region (e.g., 'us-central1')
            use_fallback: If True, skip the API and return the built-in approximate prices

        Returns:
            {
                'cpu_per_vcpu_second': float,
                'memory_per_gib_second': float,
                'requests_per_million': float,   # always 0.0: Cloud Run Jobs have no request charge
                'currency': str,
                'source': 'api' | 'fallback',
                'service': str,                  # catalog service name used
                'sku_ids': {'cpu': str, 'memory': str},
            }

        Raises:
            BillingCatalogError: if live prices can't be read (never falls back silently).
        """
        if use_fallback:
            pricing = self.FALLBACK_PRICING.copy()
            pricing['source'] = 'fallback'
            return pricing

        try:
            service_name = self._resolve_service_name()
            # Exact descriptions, so "Delayed Jobs CPU ..." and Services SKUs never match.
            wanted = {
                'cpu': f"Jobs CPU in {region}",
                'memory': f"Jobs Memory in {region}",
            }
            found: Dict[str, object] = {}

            for sku in self.client.list_skus(parent=service_name):
                for key, description in wanted.items():
                    if sku.description == description and region in sku.service_regions:
                        found[key] = sku
        except exceptions.GoogleAPICallError as e:
            raise BillingCatalogError(f"Billing Catalog API call failed: {e}") from e

        missing = [wanted[k] for k in wanted if k not in found]
        if missing:
            raise BillingCatalogError(
                f"No Cloud Run Jobs SKU found for {missing} in the catalog for region {region}"
            )

        cpu_price = self._extract_price(found['cpu'])
        mem_price = self._extract_price(found['memory'])
        if cpu_price is None or mem_price is None:
            raise BillingCatalogError("A Cloud Run Jobs SKU has no usable price")

        return {
            'cpu_per_vcpu_second': cpu_price,
            'memory_per_gib_second': mem_price,
            'requests_per_million': 0.0,
            'currency': self._extract_currency(found['cpu']),
            'source': 'api',
            'service': service_name,
            'sku_ids': {'cpu': found['cpu'].sku_id, 'memory': found['memory'].sku_id},
        }

    def _extract_price(self, sku) -> Optional[float]:
        """
        Price per usage unit of a SKU, as a float.

        The catalog returns tiers; a zero-priced first tier is a free allowance, so the
        first tier with a price above zero is used. Cloud Run Jobs SKUs have one tier.
        Usage units are 's' (vCPU-second) and 'GiBy.s' (GiB-second), the units this
        estimator uses, so no unit conversion is applied; anything else is rejected.
        """
        if not sku.pricing_info:
            return None
        expr = sku.pricing_info[0].pricing_expression
        if expr.usage_unit not in ('s', 'GiBy.s'):
            return None
        for tier in expr.tiered_rates:
            price = tier.unit_price.units + tier.unit_price.nanos / 1_000_000_000
            if price > 0:
                return price
        return None

    def _extract_currency(self, sku) -> str:
        """Extract the currency code from a SKU."""
        if not sku.pricing_info:
            return "USD"
        tiers = sku.pricing_info[0].pricing_expression.tiered_rates
        return (tiers[0].unit_price.currency_code if tiers else "") or "USD"


def get_pricing(region: str = "us-central1", use_fallback: bool = False) -> Dict[str, float]:
    """
    Convenience function to get Cloud Run pricing.
    
    Args:
        region: GCP region
        use_fallback: If True, use fallback pricing instead of API
        
    Returns:
        Pricing dictionary
    """
    client = BillingCatalogClient()
    return client.get_cloud_run_pricing(region, use_fallback)


if __name__ == "__main__":
    # Test the pricing fetch
    import sys
    
    region = sys.argv[1] if len(sys.argv) > 1 else "us-central1"
    
    print(f"Fetching Cloud Run pricing for {region}...")
    try:
        pricing = get_pricing(region)
        print(f"\nCurrent Cloud Run Pricing ({pricing['currency']}):")
        print(f"  CPU:      ${pricing['cpu_per_vcpu_second']:.8f} per vCPU-second")
        print(f"  Memory:   ${pricing['memory_per_gib_second']:.8f} per GiB-second")
        print(f"  Requests: ${pricing['requests_per_million']:.2f} per million requests")
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
