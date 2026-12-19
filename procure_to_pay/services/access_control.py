"""access_control.py - who may do what. ONE permission table, used by the screens, the REST API,
the MCP server and (through them) every AI agent, so the rules can never differ between them.

  Actor        who is acting: the person, their role, and how they reached the system
               (signed in on a screen, or a program using that person's API key).
  PERMISSIONS  the permission table of the approved design (role -> what that role may do).
  require...   small checks that raise NotAllowed with a sentence a person can understand.

Three rules sit on top of the table:
  maker-checker   the person who asked for a change can never approve it (ap-policy.pdf §AP-2.4);
                  a request an agent made counts as made by the person whose key the agent used.
  people decide   approving or rejecting anything needs a person signed in on the screens;
                  an API key (so an MCP client or an AI agent) can never approve (§AP-2.3).
  active accounts a deactivated person can do nothing, by any route.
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
    channel: str = Channel.SCREEN
    agent_name: str | None = None  # which AI agent is acting for the person, if any
    run_id: str | None = None  # which agent run, so every step of one run can be traced together

    @classmethod
    def from_user(cls, user: User, channel: str = Channel.SCREEN, agent_name: str | None = None,
                  run_id: str | None = None) -> "Actor":
        return cls(user.id, user.employee_code, user.full_name, user.role, channel, agent_name, run_id)

    @property
    def is_person_on_screen(self) -> bool:
        return self.channel == Channel.SCREEN

    @property
    def described(self) -> str:
        """'Asha Rao (Analyst)' or 'Asha Rao (Analyst) via MCP, agent matching'"""
        text = f"{self.full_name} ({self.role})"
        if not self.is_person_on_screen:
            text += f" via {self.channel.upper()}"
            if self.agent_name:
                text += f", agent {self.agent_name}"
        return text


class Permission(StrEnum):
    VIEW_RECORDS = "view records and documents"
    REQUEST_SUPPLIER_CHANGES = "request supplier changes"
    REQUEST_PURCHASING_CHANGES = "request purchase orders and goods receipts"
    REQUEST_INVOICE_CHANGES = "request invoice recording and status changes"
    DECIDE_REQUESTS = "approve or reject requests"
    APPROVE_INVOICES_FOR_PAYMENT = "approve invoices for payment"
    MANAGE_USERS_AND_KEYS = "manage users and API keys"
    VIEW_AUDIT_LOG = "view the audit log"


PERMISSIONS: dict[str, set[Permission]] = {
    Role.PROCUREMENT: {Permission.VIEW_RECORDS, Permission.REQUEST_SUPPLIER_CHANGES,
                       Permission.REQUEST_PURCHASING_CHANGES, Permission.VIEW_AUDIT_LOG},
    Role.ANALYST: {Permission.VIEW_RECORDS, Permission.REQUEST_INVOICE_CHANGES, Permission.DECIDE_REQUESTS,
                   Permission.VIEW_AUDIT_LOG},
    Role.MANAGER: {Permission.VIEW_RECORDS, Permission.DECIDE_REQUESTS, Permission.APPROVE_INVOICES_FOR_PAYMENT,
                   Permission.VIEW_AUDIT_LOG},
    Role.ADMIN: {Permission.MANAGE_USERS_AND_KEYS, Permission.VIEW_AUDIT_LOG},
}

# Which permission is needed to ASK for each kind of change.
PERMISSION_TO_REQUEST: dict[str, Permission] = {
    ChangeRequestType.CREATE_SUPPLIER: Permission.REQUEST_SUPPLIER_CHANGES,
    ChangeRequestType.UPDATE_SUPPLIER: Permission.REQUEST_SUPPLIER_CHANGES,
    ChangeRequestType.CHANGE_SUPPLIER_BANK_ACCOUNT: Permission.REQUEST_SUPPLIER_CHANGES,
    ChangeRequestType.CREATE_PURCHASE_ORDER: Permission.REQUEST_PURCHASING_CHANGES,
    ChangeRequestType.CANCEL_PURCHASE_ORDER: Permission.REQUEST_PURCHASING_CHANGES,
    ChangeRequestType.CLOSE_PURCHASE_ORDER: Permission.REQUEST_PURCHASING_CHANGES,
    ChangeRequestType.RECORD_GOODS_RECEIPT: Permission.REQUEST_PURCHASING_CHANGES,
    ChangeRequestType.RECORD_INVOICE: Permission.REQUEST_INVOICE_CHANGES,
    ChangeRequestType.UPDATE_INVOICE_STATUS: Permission.REQUEST_INVOICE_CHANGES,
}

# Which roles may DECIDE (approve or reject) each kind of request. Analysts check each other's invoice
# work; everything that changes suppliers, money owed or orders needs a Manager.
DECIDERS: dict[str, set[str]] = {
    request_type: {Role.MANAGER} for request_type in ChangeRequestType
}
DECIDERS[ChangeRequestType.RECORD_INVOICE] = {Role.ANALYST, Role.MANAGER}
DECIDERS[ChangeRequestType.UPDATE_INVOICE_STATUS] = {Role.ANALYST, Role.MANAGER}


def can(actor: Actor, permission: Permission) -> bool:
    return permission in PERMISSIONS.get(actor.role, set())


def require(actor: Actor, permission: Permission) -> None:
    if not can(actor, permission):
        raise NotAllowed(f"{actor.described} may not {permission.value}. "
                         f"Allowed for: {', '.join(roles_with(permission)) or 'nobody'}.")


def roles_with(permission: Permission) -> list[str]:
    return [role for role, permissions in PERMISSIONS.items() if permission in permissions]


def require_can_request(actor: Actor, request_type: str) -> None:
    permission = PERMISSION_TO_REQUEST.get(request_type)
    if permission is None:
        raise NotAllowed(f"'{request_type}' is not a kind of request this system knows.")
    require(actor, permission)


def require_person_on_screen(actor: Actor, what: str) -> None:
    if not actor.is_person_on_screen:
        raise NotAllowed(f"{what} needs a person signed in on the Procure-to-Pay screens. Programs and AI "
                         f"agents (here: {actor.channel.upper()}) can only prepare requests "
                         "(ap-policy.pdf §AP-2.3).")


def require_can_decide(actor: Actor, request: ChangeRequest) -> None:
    require_person_on_screen(actor, "Approving or rejecting a request")
    require(actor, Permission.DECIDE_REQUESTS)
    if actor.role not in DECIDERS.get(request.request_type, set()):
        allowed = " or ".join(sorted(DECIDERS.get(request.request_type, set())))
        raise NotAllowed(f"A request to {request.request_type.replace('_', ' ')} must be decided by a {allowed}, "
                         f"not by {actor.described}.")
    if request.requested_by_user_id == actor.user_id:
        raise NotAllowed("You asked for this change, so someone else must decide it (maker-checker, "
                         "ap-policy.pdf §AP-2.4). This includes requests your AI agent prepared for you.")
