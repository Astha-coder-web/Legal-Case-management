from __future__ import annotations

from typing import Any

BASE_URL = "https://www.law.cornell.edu/search/wex"


def reference(query: str) -> dict[str, Any]:
    """Link to Cornell Wex only; its site documentation does not grant commercial redistribution."""
    return {
        "id": f"cornell-wex:{query.casefold()}",
        "title": "Search Cornell Wex",
        "category": "Legal reference",
        "result_type": "reference_link",
        "jurisdiction": "United States",
        "definition": "Cornell Wex is a US legal dictionary and encyclopedia. Open its search page and enter this term.",
        "search_query": query,
        "source": {
            "name": "Cornell Wex",
            "url": "https://www.law.cornell.edu/wex/index",
            "entry_url": BASE_URL,
            "license": None,
            "jurisdiction": "United States",
            "integration": "Reference link only; no content is copied into LegalSmart.",
        },
    }
