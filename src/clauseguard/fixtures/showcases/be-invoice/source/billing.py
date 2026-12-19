"""Export the monetary totals block of a EUR UBL invoice."""

import xml.etree.ElementTree as ET

CAC = "urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
CBC = "urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"
ET.register_namespace("cac", CAC)
ET.register_namespace("cbc", CBC)


def monetary_total(gross, paid=0, rounding=0):
    root = ET.Element(f"{{{CAC}}}LegalMonetaryTotal")

    def amount(field, cents):
        elem = ET.SubElement(root, f"{{{CBC}}}{field}", currencyID="EUR")
        sign = "-" if cents < 0 else ""
        euros, fraction = divmod(abs(cents), 100)
        elem.text = f"{sign}{euros}.{fraction:02d}"

    amount("TaxInclusiveAmount", gross)
    if paid:
        amount("PrepaidAmount", paid)
    if rounding:
        amount("PayableRoundingAmount", rounding)
    amount("PayableAmount", gross + rounding)
    return ET.tostring(root, encoding="unicode")
