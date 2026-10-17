"""One allowlisted service contract for MCP and authenticated REST."""
from .profile import Store
from .decision import DecisionService

#: Arguments each operation accepts, exactly. Anything else is refused.
#:
#: Without this, an unrecognised argument was silently dropped by the MCP layer
#: and the call still succeeded. Nothing leaked - the grant is enforced in the
#: store, not by the caller - but a client could not tell that its request had
#: been ignored, and any parameter added later would be forwarded to the store
#: unexamined. Refusing loudly is the safer default for a policy-sensitive layer.
ACCEPTED = {
    'context_get_capabilities': frozenset(),
    'context_get_profile': frozenset({'max_chars', 'history'}),
    'context_record_observations': frozenset(
        {'entries', 'idempotency_key', 'expected_revision', 'checkpoint'}),
    'context_get_update_status': frozenset(),
    'context_acknowledge_review': frozenset(),
    'context_request_removal': frozenset(
        {'identifier', 'reason', 'expected_version', 'idempotency_key'}),
    'context_submit_memory_reports': frozenset({'report', 'idempotency_key'}),
    'bus_list_sources': frozenset(),
    'bus_search': frozenset({'query', 'limit', 'offset', 'source', 'collection',
                             'kind', 'since', 'until', 'include_body'}),
    'bus_get_item': frozenset({'identifier'}),
    'bus_get_thread': frozenset({'identifier', 'limit', 'offset'}),
    'bus_get_bundle': frozenset({'query', 'ids', 'max_chars'}),
    'bus_get_changes': frozenset({'cursor', 'limit'}),
    'decision_claim_packet': frozenset({'share_id'}),
}


class Service:
    def __init__(self, root):
        self.store = Store(root)
        self.decisions = DecisionService(self.store)
    def call(self, token, method, arguments=None):
        if not token: raise ValueError('Agent credential required')
        if method not in ACCEPTED: raise ValueError('Unknown Agent operation')
        try:
            principal=self.store.principal(token)
        except Exception as exc:
            # A refused credential is exactly what an audit trail is for. Record
            # the attempt against a digest prefix, never the token itself.
            self._log_unknown(token, method, arguments, type(exc).__name__)
            raise
        a=dict(arguments or {})
        unexpected=sorted(set(a)-ACCEPTED[method])
        if unexpected:
            self._log(principal, method, arguments, False, 'unexpected_argument')
            raise ValueError('这个操作不支持这些参数：'+'、'.join(unexpected))
        calls={
            'context_get_capabilities':lambda: self.store.capabilities(token),
            'context_get_profile':lambda: self.store.profile(token,**a),
            'context_record_observations':lambda: self.store.save(token,'profile',**a),
            'context_get_update_status':lambda: self.store.update_status(token),
            'context_acknowledge_review':lambda: self.store.acknowledge(token),
            'context_request_removal':lambda: self.store.request_removal(token,**a),
            'context_submit_memory_reports':lambda: self.store.submit_memory_reports(token,**a),
            'bus_list_sources':lambda: self.store.bus.sources(principal),
            'bus_search':lambda: self.store.bus.search(principal,**({'include_body':False}|a)),
            'bus_get_item':lambda: self.store.bus.get(principal,**a),
            'bus_get_thread':lambda: self.store.bus.thread(principal,**a),
            'bus_get_bundle':lambda: self.store.bus.bundle(principal,**a),
            'bus_get_changes':lambda: self.store.bus.changes(principal,**a),
            'decision_claim_packet':lambda: self.decisions.claim(token,**a),
        }
        try:
            result=calls[method]()
        except Exception as exc:
            self._log(principal, method, arguments, False, type(exc).__name__)
            raise
        self._log(principal, method, arguments, True, None)
        return result

    def _log(self, principal, method, arguments, allowed, detail):
        try:
            self.store.log_access(principal, method, arguments, allowed, detail)
        except Exception:
            # Auditing must never be the reason a request fails.
            pass

    def _log_unknown(self, token, method, arguments, detail):
        import hashlib
        try:
            fingerprint='unknown:'+hashlib.sha256(token.encode()).hexdigest()[:8]
            self.store.log_access(fingerprint, method, arguments, False, detail)
        except Exception:
            pass
