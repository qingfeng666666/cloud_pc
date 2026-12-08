"""Source-IP authorization for trusted LAN/WireGuard deployments (not crypto)."""
import ipaddress

CAPABILITY = 'host_ip_allowlist_v1'

def normalize_hosts(values):
    if not isinstance(values,(list,tuple,set)):
        raise ValueError('allowed_hosts must be a list of host IP addresses')
    result=set()
    for value in values:
        address=ipaddress.ip_address(value)
        if address.is_unspecified or address.is_multicast:
            raise ValueError('allowed_hosts must contain individual unicast host IPs')
        result.add(str(address))
    return result

def is_allowed(peer, allowed):
    try:return str(ipaddress.ip_address(peer)) in normalize_hosts(allowed)
    except (ValueError,TypeError):return False

def is_host_handshake(body):
    # Old CLDC hosts sent host_name=Host, without a separate role field.
    return body.get('role')=='host' if 'role' in body else body.get('host_name')=='Host'
