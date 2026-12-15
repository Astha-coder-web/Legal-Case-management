from __future__ import annotations

from typing import Any

BASE_URL = "https://indiacode.gov.in/"


def reference(query: str) -> dict[str, Any]:
    """Link to the official India Code search page without scraping or claiming an API."""
    return {
        "id": f"india-code:{query.casefold()}",
        "title": "Search India Code",
        "category": "Indian legal reference",
        "result_type": "reference_link",
        "jurisdiction": "India",
        "definition": "Open the official India Code portal and search for this term. Verify the Act, provision, and current effective text on the source site.",
        "search_query": query,
        "source": {
            "name": "India Code",
            "url": "https://indiacode.gov.in/",
            "entry_url": BASE_URL,
            "license": None,
            "jurisdiction": "India",
            "integration": "Official reference link; no public API integration was found.",
        },
    }
