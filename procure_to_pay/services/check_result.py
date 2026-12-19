"""check_result.py - the result of one check on an invoice, shown as a "check card" on the screen.

Every check says whether it passed, a one-line summary, the problems it found (in plain words) and
the policy rules it applied, so a person can always see WHY.
"""

from dataclasses import asdict, dataclass, field


@dataclass
class CheckResult:
    key: str  # three_way_match | quantities | arithmetic | gst | duplicates | supplier_status
    title: str  # e.g. "3-way match"
    passed: bool
    summary: str  # e.g. "3 of 3 lines within ±2%"
    problems: list[str] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)  # e.g. ["ap-policy.pdf §AP-4.1"]

    def to_dict(self) -> dict:
        return asdict(self)


def cite(document: str, rule_id: str) -> str:
    """How a policy rule is cited everywhere: 'ap-policy.pdf §AP-4.1'."""
    return f"{document} §{rule_id}"


AP_POLICY = "ap-policy.pdf"
GST_GUIDE = "gst-invoice-compliance-guide.pdf"
SUPPLIER_POLICY = "supplier-master-data-policy.pdf"
