"""The three roles the ledger knows about.

Kept in its own module so auth (who are you) and security (what may you do)
can both import it without importing each other.
"""
ADMIN = "admin"
CUSTOMER = "customer"
AUDITOR = "auditor"

ROLES = (ADMIN, CUSTOMER, AUDITOR)

# What an API key may be narrowed to, per role. A customer key can never carry
# "admin", so a leaked customer key cannot be widened by the key holder.
SCOPES_FOR_ROLE = {
    ADMIN: frozenset({"read", "write", "admin"}),
    CUSTOMER: frozenset({"read", "write"}),
    AUDITOR: frozenset({"read"}),
}
