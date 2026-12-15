"""Small, source-checked offline glossary for common legal searches.

Every entry is an original short summary tied to a primary statutory or court
source. This is a fallback for provider outages, not an imported third-party
dictionary or a substitute for the cited law.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any


VERIFIED_AT = "2026-12-14"

BSA = "https://indiacode.gov.in/server/api/core/bitstreams/fa0f7526-d871-41f2-a644-2a42952211f5/content"
CPC = "https://indiacode.gov.in/server/api/core/bitstreams/f8b9d8b4-cd96-4451-98a2-bcd55a950a4f/content"
BNSS = "https://indiacode.gov.in/server/api/core/bitstreams/73f93470-5f6a-4f0f-bc23-1309e32b9554/content"
CONSTITUTION = "https://indiacode.gov.in/server/api/core/bitstreams/2bd776ff-891e-444c-9344-f63df7b299fc/content"
POWER_OF_ATTORNEY_ACT = "https://www.indiacode.nic.in/bitstream/123456789/2360/1/a1882-07.pdf"


def _entry(
    key: str,
    term: str,
    definition: str,
    simple_explanation: str,
    citation: str,
    url: str,
    *,
    aliases: tuple[str, ...] = (),
    jurisdiction: str = "India",
    example: str = "",
    related_terms: tuple[str, ...] = (),
    legal_context: str = "",
) -> dict[str, Any]:
    return {
        "key": key,
        "term": term,
        "aliases": aliases,
        "definition": definition,
        "simple_explanation": simple_explanation,
        "citation": citation,
        "url": url,
        "jurisdiction": jurisdiction,
        "example": example,
        "related_terms": related_terms,
        "legal_context": legal_context,
    }


ENTRIES = (
    _entry(
        "burden-of-proof",
        "Burden of Proof",
        "The responsibility to establish facts that a party asks a court to rely on. Under section 104 of the Bharatiya Sakshya Adhiniyam, a person seeking judgment based on asserted facts must prove them; sections 105 and 106 address who carries the burden in a proceeding and as to a particular fact.",
        "A party generally has to prove the facts supporting the result it asks the court to give, subject to specific rules that can place a burden elsewhere.",
        "Bharatiya Sakshya Adhiniyam, 2023, sections 104–106",
        BSA,
        aliases=("onus of proof",),
        example="If a claim depends on facts asserted by a party, section 104 requires that party to prove those facts, subject to the Act and other applicable law.",
        related_terms=("Evidence", "Presumption", "Presumption of Innocence"),
        legal_context="India; evidence law. The burden can shift under particular statutory provisions.",
    ),
    _entry(
        "oral-evidence",
        "Oral Evidence",
        "Under sections 2(1)(e), 54 and 55 of the Bharatiya Sakshya Adhiniyam, oral evidence consists of witness statements permitted or required by the court about facts under inquiry. Section 55 generally requires it to be direct.",
        "Evidence given by a witness in court about what the witness directly perceived, subject to the statute's rules and exceptions.",
        "Bharatiya Sakshya Adhiniyam, 2023, sections 2(1)(e), 54–55",
        BSA,
        example="A witness describing what they personally saw is an example of direct oral evidence.",
        related_terms=("Evidence", "Documentary Evidence"),
        legal_context="India; evidence law.",
    ),
    _entry(
        "evidence",
        "Evidence",
        "For proceedings governed by the Bharatiya Sakshya Adhiniyam, section 2(1)(e) includes witness statements that the court permits or requires, and documents—including electronic or digital records—produced for the court's inspection.",
        "Information presented in a proceeding in a form the applicable evidence law recognizes, including testimony and qualifying records.",
        "Bharatiya Sakshya Adhiniyam, 2023, section 2(1)(e)",
        BSA,
        aliases=("proof",),
        example="A witness's permitted statement and a digital record produced for inspection can each fall within the Act's definition.",
        related_terms=("Oral Evidence", "Burden of Proof", "Documentary Evidence"),
        legal_context="India; the applicable evidence statute and proceeding determine admissibility and weight.",
    ),
    _entry(
        "presumption",
        "Presumption",
        "A conclusion the law permits or directs a court to draw from specified facts. Under section 2 of the Bharatiya Sakshya Adhiniyam, a 'may presume' fact can be treated as proved unless disproved or the court may require proof; a 'shall presume' fact is treated as proved unless disproved. Section 119 gives a further, fact-specific discretion.",
        "A rule that lets or requires a court to infer one fact from others. Whether it can be rebutted depends on the particular statute and wording.",
        "Bharatiya Sakshya Adhiniyam, 2023, sections 2(1)(h), 2(1)(l) and 119",
        BSA,
        related_terms=("Burden of Proof", "Presumption of Innocence"),
        legal_context="India; the Act distinguishes 'may presume' and 'shall presume'.",
    ),
    _entry(
        "presumption-of-innocence",
        "Presumption of Innocence",
        "A basic criminal-law principle that an accused is treated as innocent until guilt is established according to law. The Supreme Court of India has recognized this principle while also noting that legislation may create particular reverse burdens.",
        "The prosecution must establish guilt under the applicable law; an accused is not presumed guilty merely because they have been charged.",
        "Supreme Court of India, judgment dated 6 February 2018",
        "https://api.sci.gov.in/supremecourt/2017/42363/42363_2017_Judgement_06-Feb-2018.pdf",
        aliases=("innocent until proven guilty",),
        example="A charge alone does not prove guilt; the court decides the case using the applicable burden and standard of proof.",
        related_terms=("Burden of Proof", "Evidence"),
        legal_context="India; subject to statutory provisions that may place a specific evidential or legal burden on an accused.",
    ),
    _entry(
        "habeas-corpus",
        "Habeas Corpus",
        "A writ through which a court can require a detained person to be brought before it and examine the legality of the detention. Articles 32 and 226 of the Constitution expressly include writs in the nature of habeas corpus among the writs the Supreme Court and High Courts may issue within their constitutional powers.",
        "A court process for reviewing whether a person's detention is lawful.",
        "Constitution of India, articles 32 and 226",
        CONSTITUTION,
        aliases=("writ of habeas corpus",),
        example="A detained person or someone acting for them may seek a writ asking the competent court to review the detention.",
        related_terms=("Jurisdiction", "Writ Petition"),
        legal_context="India; the constitutional court and the grounds for relief depend on the case.",
    ),
    _entry(
        "mens-rea",
        "Mens Rea",
        "Latin for a guilty mind; in Indian criminal-law decisions it describes the mental element associated with an offence, such as intention, knowledge or another state specified by the law. Whether it is required depends on the offence and statute.",
        "The mental element the prosecution may need to prove for a particular offence; the required state of mind varies by law.",
        "Supreme Court of India, judgment dated 21 February 2024",
        "https://api.sci.gov.in/supremecourt/2019/15557/15557_2019_13_14_50688_Judgement_21-Feb-2024.pdf",
        jurisdiction="India",
        example="For an offence requiring intention, the prosecution must prove the required intention as part of the offence.",
        related_terms=("Actus Reus", "Burden of Proof"),
        legal_context="India; a statute may expressly or by necessary implication alter the usual requirement.",
    ),
    _entry(
        "res-judicata",
        "Res Judicata",
        "Latin for 'a matter judged'. Section 11 of the Code of Civil Procedure bars a court from trying a matter that was directly and substantially in issue between the same parties (or those claiming through them), litigating under the same title, before a competent court, and was heard and finally decided there.",
        "A final decision can prevent the same parties from litigating the same issue again when the statutory requirements are met.",
        "Code of Civil Procedure, 1908, section 11",
        CPC,
        jurisdiction="India",
        example="A party cannot ordinarily reopen an issue that satisfies every requirement in section 11 after a competent court has finally decided it.",
        related_terms=("Jurisdiction", "Final Judgment"),
        legal_context="India; section 11 contains specific requirements and explanations.",
    ),
    _entry(
        "power-of-attorney",
        "Power of Attorney",
        "An instrument that empowers a specified person to act for and in the name of the person who executes it, as defined in section 1A of the Powers-of-Attorney Act, 1882. The instrument's scope controls the authority granted.",
        "A written instrument authorizing another person to act for the person who executed it, within the authority it grants.",
        "Powers-of-Attorney Act, 1882, section 1A",
        POWER_OF_ATTORNEY_ACT,
        jurisdiction="India",
        example="A principal may authorize an agent to execute specified documents on the principal's behalf.",
        related_terms=("Agency", "Principal", "Agent"),
        legal_context="India; this definition does not establish that a particular instrument is valid or sufficient for a transaction.",
    ),
    _entry(
        "anticipatory-bail",
        "Anticipatory Bail",
        "A direction for release on bail if a person is arrested. Section 482 of the Bharatiya Nagarik Suraksha Sanhita allows a person who has reason to believe they may be arrested for a non-bailable offence to apply to the High Court or Court of Session for such a direction.",
        "A person who reasonably fears arrest for a non-bailable offence may ask the High Court or Court of Session for a bail direction that would apply if arrest occurs; it is not automatic.",
        "Bharatiya Nagarik Suraksha Sanhita, 2023, section 482",
        BNSS,
        aliases=("pre-arrest bail",),
        example="A person anticipating arrest may apply under section 482; the court decides whether to grant relief and on what conditions.",
        related_terms=("Bail", "Non-Bailable Offence"),
        legal_context="India; section 482 and its statutory conditions apply.",
    ),
    _entry(
        "negligence",
        "Negligence",
        "A failure to meet a duty of care that causes legally recognized harm. The Supreme Court of India describes the essential components of a negligence claim as duty, breach and resulting damage; the required standard depends on the facts and legal context.",
        "A person owed a duty of care, failed to meet the required standard, and that breach caused damage.",
        "Supreme Court of India, judgment dated 19 October 2023",
        "https://api.sci.gov.in/supremecourt/2018/10280/10280_2018_9_1503_47833_Judgement_19-Oct-2023.pdf",
        example="A negligence claim generally examines the duty owed, how it was breached and whether that breach caused the claimed harm.",
        related_terms=("Duty of Care", "Causation", "Damages"),
        legal_context="India; the elements and standard depend on the cause of action, including any professional or statutory rules.",
    ),
    _entry(
        "jurisdiction",
        "Jurisdiction",
        "A court's legal authority to hear and decide a matter. For example, section 9 of the Code of Civil Procedure gives civil courts jurisdiction over suits of a civil nature unless their cognizance is expressly or impliedly barred; other laws define subject-matter, territorial and pecuniary limits.",
        "The law-defined authority of a court to deal with a particular case, including its subject, territory and permitted powers.",
        "Code of Civil Procedure, 1908, sections 9 and 15–20",
        CPC,
        example="A court may have authority over a type of case but not over a dispute filed outside its territorial limits.",
        related_terms=("Territorial Jurisdiction", "Subject-Matter Jurisdiction", "Res Judicata"),
        legal_context="India; the governing statute and facts determine the competent court.",
    ),
)


def find(query: str) -> list[dict[str, Any]]:
    """Return exact normalized glossary matches with source attribution attached."""
    key = " ".join(query.casefold().split())
    matches = []
    for entry in ENTRIES:
        names = (entry["term"], *entry["aliases"])
        if key not in {" ".join(name.casefold().split()) for name in names}:
            continue
        matches.append({
            "id": f"offline-glossary:{entry['key']}",
            "title": entry["term"],
            "category": "Legal",
            "result_type": "curated_legal_term",
            "language": "en",
            "jurisdiction": entry["jurisdiction"],
            "definition": entry["definition"],
            "simple_explanation": entry["simple_explanation"],
            "example": entry["example"],
            "legal_context": entry["legal_context"],
            "related_terms": list(entry["related_terms"]),
            "verification_status": "verified",
            "last_verified_at": VERIFIED_AT,
            "exact_match": key == " ".join(entry["term"].casefold().split()),
            "source": {
                "name": "LegalSmart legal glossary",
                "url": entry["url"],
                "entry_url": entry["url"],
                "attribution": entry["citation"] + " (plain-language summary)",
                "jurisdiction": entry["jurisdiction"],
                "is_official": entry["url"].startswith(("https://indiacode.gov.in/", "https://www.indiacode.nic.in/", "https://api.sci.gov.in/")),
            },
        })
    return deepcopy(matches)
