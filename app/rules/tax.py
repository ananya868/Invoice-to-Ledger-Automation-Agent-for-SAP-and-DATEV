"""German VAT validation: valid rates, line-tax arithmetic, reverse-charge
eligibility (Sec. 13b UStG, EU cross-border B2B only), and the import-VAT
carve-out (non-EU vendors always routed to a human - different mechanism
entirely, not reasoned about here)."""

from decimal import Decimal

from app.config import settings
from app.models import Vendor
from app.rules.exceptions import ExceptionRecord

EU_COUNTRY_CODES = {
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR",
    "HU", "IE", "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK",
    "SI", "ES", "SE",
}


def validate_tax(extracted: dict, vendor: Vendor) -> list[ExceptionRecord]:
    exceptions: list[ExceptionRecord] = []
    valid_rates = {Decimal(str(r)) for r in settings.valid_vat_rates}

    computed_tax_total = Decimal("0.00")
    has_reverse_charge = False

    for line in extracted.get("lines", []):
        rate = Decimal(str(line["vat_rate"]))
        line_number = line.get("line_number")

        if rate not in valid_rates:
            exceptions.append(
                ExceptionRecord(
                    code="invalid_vat_rate",
                    line_number=line_number,
                    message=f"VAT rate {rate}% is not a recognized German rate",
                )
            )

        line_net = Decimal(str(line["line_net_amount"]))
        computed_tax_total += (line_net * rate / Decimal("100")).quantize(Decimal("0.01"))

        if line.get("vat_category") == "reverse_charge":
            has_reverse_charge = True
            if rate != Decimal("0.00"):
                exceptions.append(
                    ExceptionRecord(
                        code="reverse_charge_invalid",
                        line_number=line_number,
                        message="Reverse-charge line must be taxed at 0%",
                    )
                )

    total_tax = extracted.get("total_tax_amount")
    if total_tax is not None:
        tolerance = Decimal(str(settings.rounding_tolerance_abs))
        if abs(computed_tax_total - Decimal(str(total_tax))) > tolerance:
            exceptions.append(
                ExceptionRecord(
                    code="tax_arithmetic_mismatch",
                    message=f"Sum of line taxes ({computed_tax_total}) does not equal stated total tax ({total_tax})",
                )
            )

    is_domestic = vendor.country_code == "DE"
    is_non_eu = vendor.country_code not in EU_COUNTRY_CODES

    if is_non_eu:
        exceptions.append(
            ExceptionRecord(
                code="import_vat_scenario",
                message=f"Vendor country {vendor.country_code} is outside the EU - import VAT, always routed to human",
            )
        )

    if has_reverse_charge and not is_non_eu:
        if is_domestic:
            exceptions.append(
                ExceptionRecord(
                    code="reverse_charge_invalid",
                    message="Reverse-charge claimed for a domestic (DE) vendor - only valid for EU cross-border B2B",
                )
            )
        elif not extracted.get("legal_reference_text"):
            exceptions.append(
                ExceptionRecord(
                    code="reverse_charge_invalid",
                    message="Reverse-charge claimed without the required legal reference text (Sec. 13b UStG)",
                )
            )

    return exceptions
