"""access_control.py - who may do what. ONE permission table, used by the REST API, the MCP server and
(through them) every AI agent, so the rules can never differ between them.

  Actor        who is acting: the person logged in on the agent page (or named by an MCP client), their role, and how
               the call reached the system (mcp, agent or page).
  PERMISSIONS  the three roles and what each may do.
  require...   small checks that raise NotAllowed with a sentence a person can understand.

Three rules sit on top of the table:
  duties split  Procurement asks for supplier, order and goods-receipt changes; an Analyst asks for
                 invoice changes; a Manager approves or rejects them all. Whoever orders the goods
                 never books the invoice (ap-policy.pdf §AP-2.3).
  people decide  approving or rejecting needs a person on the agent page (the page key). The MCP
                 server, and so every AI agent, can only ask (ap-policy.pdf §AP-2.3).
  maker-checker  the person who asked for a change can never decide it (ap-policy.pdf §AP-2.4);
                 a request an agent made counts as made by the person it acted for.
"""

from dataclasses import dataclass
from enum import StrEnum

from procure_to_pay.database.tables import ChangeRequest, ChangeRequestType, Channel, Role, User
from procure_to_pay.services.errors import NotAllowed


@dataclass(frozen=True)
class Actor:
    user_id: int
    employee_code: str
    full_name: str
    role: str
    channel: str = Channel.PAGE
    agent_name: str | None = None  # which AI agent is acting for the person, if any
    run_id: str | None = None  # which agent run, so every step of one run can be traced together

    @classmethod
    def from_user(cls, user: User, channel: str = Channel.PAGE, agent_name: str | None = None,
                  run_id: str | None = None) -> "Actor":
        return cls(user.id, user.employee_code, user.full_name, user.role, channel, agent_name, run_id)

    @property
    def is_person_on_page(self) -> bool:
        return self.channel == Channel.PAGE

    @property
    def described(self) -> str:
        """'Asha Rao (Analyst)' or 'Asha Rao (Analyst) via MCP, agent matching'"""
        text = f"{self.full_name} ({self.role})"
        if not self.is_person_on_page:
            text += f" via {self.channel.upper()}"
            if self.agent_name:
                text += f", agent {self.agent_name}"
        return text


class Permission(StrEnum):
    VIEW_RECORDS = "view records and documents"
    REQUEST_PURCHASING_CHANGES = "ask for supplier, purchase order and goods receipt changes"
    REQUEST_INVOICE_CHANGES = "ask for invoice changes"
    DECIDE_REQUESTS = "approve or reject requests"
    VIEW_AUDIT_LOG = "view the audit log"


PERMISSIONS: dict[str, set[Permission]] = {
    Role.PROCUREMENT: {Permission.VIEW_RECORDS, Permission.REQUEST_PURCHASING_CHANGES, Permission.VIEW_AUDIT_LOG},
    Role.ANALYST: {Permission.VIEW_RECORDS, Permission.REQUEST_INVOICE_CHANGES, Permission.VIEW_AUDIT_LOG},
    Role.MANAGER: {Permission.VIEW_RECORDS, Permission.DECIDE_REQUESTS, Permission.VIEW_AUDIT_LOG},
}


# Which permission each kind of request needs.
PERMISSION_TO_REQUEST: dict[str, Permission] = {
    ChangeRequestType.CREATE_SUPPLIER: Permission.REQUEST_PURCHASING_CHANGES,
    ChangeRequestType.UPDATE_SUPPLIER_STATUS: Permission.REQUEST_PURCHASING_CHANGES,
    ChangeRequestType.CREATE_PURCHASE_ORDER: Permission.REQUEST_PURCHASING_CHANGES,
    ChangeRequestType.UPDATE_PURCHASE_ORDER_STATUS: Permission.REQUEST_PURCHASING_CHANGES,
    ChangeRequestType.RECORD_GOODS_RECEIPT: Permission.REQUEST_PURCHASING_CHANGES,
    ChangeRequestType.RECORD_INVOICE: Permission.REQUEST_INVOICE_CHANGES,
    ChangeRequestType.UPDATE_INVOICE_STATUS: Permission.REQUEST_INVOICE_CHANGES,
}


def can(actor: Actor, permission: Permission) -> bool:
    return permission in PERMISSIONS.get(actor.role, set())


def require(actor: Actor, permission: Permission) -> None:
    if not can(actor, permission):
        allowed = " or ".join(role for role, permissions in PERMISSIONS.items() if permission in permissions)
        raise NotAllowed(f"{actor.described} may not {permission.value}. Allowed for: {allowed or 'nobody'}.")


def require_can_request(actor: Actor, request_type: str) -> None:
    if request_type not in PERMISSION_TO_REQUEST:
        raise NotAllowed(f"'{request_type}' is not a kind of request this system knows.")
    needed = PERMISSION_TO_REQUEST[request_type]
    if can(actor, needed):
        return
    if actor.role == Role.MANAGER:
        raise NotAllowed(f"{actor.described} may not ask for changes: Procurement and Analysts ask; "
                         "Managers approve them.")
    asker = " or ".join(role for role, permissions in PERMISSIONS.items() if needed in permissions)
    raise NotAllowed(f"{actor.described} may not ask for '{request_type}': only {asker} may "
                     "(segregation of duties, ap-policy.pdf §AP-2.3).")


def require_person_on_page(actor: Actor, what: str) -> None:
    if not actor.is_person_on_page:
        raise NotAllowed(f"{what} needs a person on the agent page. Programs and AI agents "
                         f"(here: {actor.channel.upper()}) can only ask for changes (ap-policy.pdf §AP-2.3).")


def require_can_decide(actor: Actor, request: ChangeRequest) -> None:
    require_person_on_page(actor, "Approving or rejecting a request")
    if not can(actor, Permission.DECIDE_REQUESTS):
        raise NotAllowed(f"Only a Manager may approve or reject requests, not {actor.described}.")
    if request.requested_by_user_id == actor.user_id:
        raise NotAllowed("You asked for this change, so someone else must decide it (maker-checker, "
                         "ap-policy.pdf §AP-2.4). This includes requests your AI agent prepared for you.")
