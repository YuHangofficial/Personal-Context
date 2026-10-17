"""Structured error codes for the agent-facing transport (P2-1).

The store keeps raising its existing exception types with their human-readable
messages - those are what the owner page and the test suite assert on. This
module only translates them into stable machine-readable codes at the transport
edge, so an Agent client can branch on `code` instead of parsing sentences.

Mapping to HTTP statuses preserves the behaviour the existing tests pin down:
Denied stays 403, input errors stay 400, and so on.
"""
from __future__ import annotations

import sqlite3

from .store import Denied

#: Codes from the Phase 1 contract, plus INVALID_INPUT for everything else.
INVALID_SCHEMA = 'INVALID_SCHEMA'
UNAUTHORIZED = 'UNAUTHORIZED'
FORBIDDEN = 'FORBIDDEN'
NOT_FOUND = 'NOT_FOUND'
CONFLICT = 'CONFLICT'
DUPLICATE_REQUEST = 'DUPLICATE_REQUEST'
REVIEW_REQUIRED = 'REVIEW_REQUIRED'
STORAGE_ERROR = 'STORAGE_ERROR'
INVALID_INPUT = 'INVALID_INPUT'


def code_for(exc):
    """Return (http_status, code) for one exception. Never raises itself."""
    if isinstance(exc, Denied):
        return 403, FORBIDDEN
    message = str(exc)
    if '同一提交标识' in message:
        return 409, DUPLICATE_REQUEST
    if '需要你确认' in message or '需要确认' in message:
        return 202, REVIEW_REQUIRED
    if ('已变化' in message or '刚刚被别处改过' in message or '已不再有效' in message
            or '你读到的是第' in message):
        return 409, CONFLICT
    if '不存在' in message or '找不到' in message or '不可用' in message:
        return 404, NOT_FOUND
    if isinstance(exc, sqlite3.Error):
        return 500, STORAGE_ERROR
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        return 400, INVALID_INPUT
    return 500, STORAGE_ERROR
