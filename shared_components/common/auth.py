"""Mutual PSK challenge-response and replay-bounded registration proofs.

No secrets are sent on the wire. Transport confidentiality is provided by the
trusted LAN/VPN; this handshake authenticates the configured peer, not TLS.
"""
import hashlib
import hmac
import json
import re
import secrets
import time

CAPABILITY = 'host_auth_v1'
CHALLENGE, PROOF = 0x0004, 0x0005


def valid_key(key):
    return isinstance(key, str) and re.fullmatch(r'[a-fA-F0-9]{64}', key) is not None


def nonce(): return secrets.token_hex(32)


def proof(key, client_nonce, server_nonce, role):
    if not valid_key(key): raise ValueError('Configure a 64-hex auth_key before connecting')
    if role not in ('client', 'server') or any(not re.fullmatch(r'[a-f0-9]{64}', str(n)) for n in (client_nonce, server_nonce)):
        raise ValueError('Invalid authentication challenge')
    message = 'CLDC-AUTH-v1\n' + role + '\n' + client_nonce + '\n' + server_nonce
    return hmac.new(bytes.fromhex(key), message.encode('ascii'), hashlib.sha256).hexdigest()


def check(key, client_nonce, server_nonce, role, value):
    return isinstance(value, str) and hmac.compare_digest(proof(key, client_nonce, server_nonce, role), value)


def registration_signature(key, body):
    if not valid_key(key): raise ValueError('Invalid registration authentication key')
    fields = {k: body[k] for k in ('operation','session_id','slave_port','nonce','timestamp')}
    encoded = json.dumps(fields,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()
    return hmac.new(bytes.fromhex(key),b'CLDC-REGISTER-v1\n'+encoded,hashlib.sha256).hexdigest()


def sign_registration(key, body):
    result = dict(body, nonce=nonce(), timestamp=int(time.time()))
    result['auth_proof'] = registration_signature(key, result)
    return result


class RegistrationVerifier:
    def __init__(self): self.used = {}
    def verify(self, key, body):
        now = time.time()
        self.used = {n: expiry for n,expiry in self.used.items() if expiry > now}
        try:
            stamp=body['timestamp'];n=body['nonce'];value=body['auth_proof']
            if type(stamp) is not int or abs(now-stamp)>60 or not re.fullmatch(r'[a-f0-9]{64}',n): return False
            token=(hashlib.sha256(bytes.fromhex(key)).hexdigest(),n)
            if token in self.used or len(self.used)>=4096: return False
            if not isinstance(value,str) or not hmac.compare_digest(registration_signature(key,body),value): return False
            self.used[token]=now+120
            return True
        except (KeyError,TypeError,ValueError): return False
