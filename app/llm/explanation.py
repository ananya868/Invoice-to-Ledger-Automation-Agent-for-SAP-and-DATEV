"""Turns a list of raw exception codes into a short, human-readable German
explanation for the AP reviewer - the "expensive tier" use case: low volume
(only invoices that actually land in the exception queue), judgment/language
heavy, worth paying for a stronger model."""

from pydantic import BaseModel

from app.llm.client import complete_structured

SYSTEM_PROMPT = (
    "Du bist ein erfahrener Sachbearbeiter in der Kreditorenbuchhaltung eines "
    "deutschen Unternehmens. Du erhaelt eine Liste technischer Pruefungsfehler "
    "(Exceptions) zu einer Eingangsrechnung und sollst sie fuer eine/n "
    "menschliche/n Prueferin/Pruefer kurz, klar und auf Deutsch zusammenfassen: "
    "was ist das Problem, und was sollte als naechstes geprueft werden. "
    "Sei praezise und sachlich, keine Floskeln."
)


class ExceptionExplanation(BaseModel):
    summary_de: str
    recommended_action_de: str


def explain_exceptions(
    invoice_number: str,
    vendor_name: str,
    total_gross_amount: str,
    exceptions: list[dict],
) -> ExceptionExplanation:
    exceptions_text = "\n".join(
        f"- [{exc['severity']}/{exc['category']}] {exc['code']}: {exc['message']}"
        + (f" (Zeile {exc['line_number']})" if exc.get("line_number") else "")
        for exc in exceptions
    )

    user_prompt = (
        f"Rechnung {invoice_number} von {vendor_name}, Bruttobetrag {total_gross_amount} EUR.\n\n"
        f"Gefundene Probleme:\n{exceptions_text}\n\n"
        "Fasse zusammen, was das eigentliche Problem ist, und was die pruefende "
        "Person als naechstes tun sollte."
    )

    return complete_structured(
        tier="expensive",
        stage="exception_explanation",
        system_prompt=SYSTEM_PROMPT,
        user_prompt=user_prompt,
        response_model=ExceptionExplanation,
        temperature=0.3,
    )
