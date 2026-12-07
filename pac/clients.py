"""Authoritative registry of first-class PAC connection names.

A connection *name* is the human-facing label recorded on the `clients` row and
in config-audit metadata. It is not an authentication secret: the bearer token
(and its stored SHA-256 digest) is the identity. The name only lets the owner and
the audit trail say which agent a credential belongs to.

This tuple is the single authoritative list of names PAC admits. Issuance
(`Store.connect`, `profile.Store.connect_user`) validates against it instead of
repeating literals, so adding a name here is the only place a new first-class
connection label is defined. Names whose local client configuration PAC can
write are listed separately in `CONFIG_CLIENTS`; `nous` is deliberately not one
of them - the claim client reads its token from a key file and needs no client
config rewrite.
"""

#: First-class connection names admitted by this build.
CONNECTION_NAMES = ('codex', 'claude-code', 'nous')

#: Connection names PAC can also write a local client configuration for.
#: This is a narrower, separate concern from being an admitted connection name.
CONFIG_CLIENTS = ('codex', 'claude-code')
