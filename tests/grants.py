"""Explicit grants for tests that need a client with a known, stated policy.

`Store.connect_user` has no default grant - a missing policy means no access, and
omitted categories are refused - so a test that wants an unrestricted AI client
says so here instead of relying on an implicit "everything".
"""
from pac.store import PROFILE_KEYS

#: Every category, and permission to propose additions.
FULL = {'can_write': True, 'categories': sorted(PROFILE_KEYS)}
#: Every category, read-only.
READ_ALL = {'can_write': False, 'categories': sorted(PROFILE_KEYS)}
