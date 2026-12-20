"""Role-based access control.

Permissions are checked in Python on every protected action, from the
user's role. Only the owner role has users.manage, so nobody else can create
users, set passwords or change roles, including their own.

Business authority (decided by the System Owner, 2026-12-01):
  * Outbound messages: the owner approves everything. A sales manager may
    approve first-contact emails in the languages they own (Amira: Spanish)
    when they contain no prices or commercial terms (app/approvals.py).
  * Executing an approved message (messages.send: placing it in Gmail Drafts,
    or recording a WhatsApp/LinkedIn send) is done by the seller the company is
    assigned to, from their own mailbox. Sales agents have it too (2026-12-06),
    so an Italian seller account can send its own approved Italian emails.
  * Sending from the app (messages.send_direct, owner only, 2026-12-20): "Approve
    and send" and "Approve all and send" send at once from the assigned seller's
    mailbox (Amira's Ocean Air Gmail). Plain "Approve" and "Approve all → Gmail
    Drafts" only place emails in that mailbox's Gmail Drafts.
  * Discounts: up to and including 15% by the Operational Manager (Amira,
    role sales_manager), above 15% by the VP. The System Owner is the
    technical administrator and has NO discount authority. Nobody approves
    their own request (app/pricing.py and a database CHECK).
"""
from __future__ import annotations

from enum import Enum


class Perm(str, Enum):
    USERS_MANAGE = "users.manage"            # create users, set passwords, change roles
    AUDIT_VIEW = "audit.view"
    LEADS_VIEW = "leads.view"
    LEADS_EDIT = "leads.edit"
    LEADS_REASSIGN = "leads.reassign"
    DISCOVERY_RUN = "discovery.run"          # internet search for new companies (costs money)
    DRAFTS_CREATE = "drafts.create"
    MESSAGES_APPROVE = "messages.approve"                  # any outbound message
    MESSAGES_APPROVE_FIRST_CONTACT = "messages.approve_first_contact"  # own languages, no commercial terms
    MESSAGES_SEND = "messages.send"          # execute an approved message
    MESSAGES_SEND_DIRECT = "messages.send_direct"  # "Approve and send": the app sends it (owner only)
    INTERACTIONS_LOG = "interactions.log"    # record calls, meetings, notes, manual sends
    QUOTES_CREATE = "quotes.create"
    QUOTES_APPROVE = "quotes.approve"        # issue a quotation (commercial commitment)
    DISCOUNT_APPROVE_STANDARD = "discount.approve_standard"  # up to and including 15%
    DISCOUNT_APPROVE_HIGH = "discount.approve_high"          # above 15%
    BOOKINGS_EDIT = "bookings.edit"
    CATALOGUE_VIEW = "catalogue.view"
    CATALOGUE_EDIT = "catalogue.edit"        # create and edit drafts, add public/reference prices
    CATALOGUE_APPROVE = "catalogue.approve"  # approve items for use in outreach
    PARTNER_PRICES_EDIT = "partner_prices.edit"
    ASSETS_APPROVE = "assets.approve"
    SUPPRESSION_MANAGE = "suppression.manage"
    REPORTS_VIEW = "reports.view"
    SETTINGS_MANAGE = "settings.manage"      # templates, terminology, language owners


ALL = frozenset(Perm)
_DISCOUNT = frozenset({Perm.DISCOUNT_APPROVE_STANDARD, Perm.DISCOUNT_APPROVE_HIGH})

ROLE_PERMISSIONS: dict[str, frozenset[Perm]] = {
    "owner": ALL - _DISCOUNT,
    "sales_manager": frozenset({
        Perm.LEADS_VIEW, Perm.LEADS_EDIT, Perm.DISCOVERY_RUN, Perm.DRAFTS_CREATE,
        Perm.MESSAGES_APPROVE_FIRST_CONTACT, Perm.MESSAGES_SEND, Perm.INTERACTIONS_LOG,
        Perm.QUOTES_CREATE, Perm.DISCOUNT_APPROVE_STANDARD, Perm.BOOKINGS_EDIT,
        Perm.REPORTS_VIEW, Perm.CATALOGUE_VIEW, Perm.CATALOGUE_EDIT, Perm.SUPPRESSION_MANAGE,
    }),
    "vp": frozenset({
        Perm.LEADS_VIEW, Perm.DISCOUNT_APPROVE_STANDARD, Perm.DISCOUNT_APPROVE_HIGH,
        Perm.MESSAGES_APPROVE, Perm.QUOTES_APPROVE, Perm.REPORTS_VIEW, Perm.AUDIT_VIEW,
        Perm.CATALOGUE_VIEW, Perm.PARTNER_PRICES_EDIT,
    }),
    "sales_agent": frozenset({
        Perm.LEADS_VIEW, Perm.LEADS_EDIT, Perm.DRAFTS_CREATE, Perm.QUOTES_CREATE,
        Perm.INTERACTIONS_LOG, Perm.CATALOGUE_VIEW, Perm.MESSAGES_SEND,
    }),
    "viewer": frozenset({Perm.LEADS_VIEW, Perm.REPORTS_VIEW, Perm.CATALOGUE_VIEW}),
}


class PermissionDenied(PermissionError):
    pass


def role_permissions(role_code: str) -> frozenset[Perm]:
    return ROLE_PERMISSIONS.get(role_code, frozenset())
