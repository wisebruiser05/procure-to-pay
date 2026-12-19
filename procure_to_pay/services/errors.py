"""errors.py - the kinds of "no" the system can say, each with a message a person can read.

Screens show the message on the page, the REST API returns it as {"error": "..."}, and the MCP
server passes it on as "REFUSED: ..." or "ERROR: ...". Nothing ever crashes with a raw traceback.
"""


class NotAllowed(Exception):
    """The person (or the program acting for them) is not allowed to do this.
    Example: an Analyst trying to approve an invoice for payment."""


class BusinessRuleError(Exception):
    """The request is understood but breaks a business rule or refers to something that does not exist.
    Example: approving an invoice that is on hold, or a purchase order number that does not exist."""


class NotFound(BusinessRuleError):
    """The record asked for does not exist (the REST API answers 404).
    Example: purchase order PO-9999."""
