"""Role-based access control.

Permissions are checked in Python on every protected action, from the
user's role. Only the owner role has users.manage, so nobody else can create
users, issue invitation codes or change roles, including their own.
"""
from __future__ import annotations

from enum import Enum


class Perm(str, Enum):
    USERS_MANAGE = "users.manage"            # create users, issue/revoke/rotate tokens, change roles
    AUDIT_VIEW = "audit.view"
    LEADS_VIEW = "leads.view"
    LEADS_EDIT = "leads.edit"
    LEADS_REASSIGN = "leads.reassign"
    DRAFTS_CREATE = "drafts.create"
    MESSAGES_APPROVE = "messages.approve"
    MESSAGES_SEND = "messages.send"
    QUOTES_CREATE = "quotes.create"
    DISCOUNT_APPROVE_STANDARD = "discount.approve_standard"  # up to and including 15%
    DISCOUNT_APPROVE_HIGH = "discount.approve_high"          # above 15%
    CATALOGUE_EDIT = "catalogue.edit"
    REPORTS_VIEW = "reports.view"


ALL = frozenset(Perm)

ROLE_PERMISSIONS: dict[str, frozenset[Perm]] = {
    "owner": ALL,
    "sales_manager": frozenset({
        Perm.LEADS_VIEW, Perm.LEADS_EDIT, Perm.DRAFTS_CREATE, Perm.MESSAGES_APPROVE,
        Perm.MESSAGES_SEND, Perm.QUOTES_CREATE, Perm.DISCOUNT_APPROVE_STANDARD,
        Perm.REPORTS_VIEW,
    }),
    "vp": frozenset({
        Perm.LEADS_VIEW, Perm.DISCOUNT_APPROVE_STANDARD, Perm.DISCOUNT_APPROVE_HIGH,
        Perm.MESSAGES_APPROVE, Perm.REPORTS_VIEW, Perm.AUDIT_VIEW,
    }),
    "sales_agent": frozenset({
        Perm.LEADS_VIEW, Perm.LEADS_EDIT, Perm.DRAFTS_CREATE, Perm.QUOTES_CREATE,
    }),
    "viewer": frozenset({Perm.LEADS_VIEW, Perm.REPORTS_VIEW}),
}


class PermissionDenied(PermissionError):
    pass


def role_permissions(role_code: str) -> frozenset[Perm]:
    return ROLE_PERMISSIONS.get(role_code, frozenset())
