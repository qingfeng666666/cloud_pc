"""Descriptive file-interface policy, never an exec sandbox claim."""
CAPABILITY='directory_access_v1'

def normalize(value):
    if not isinstance(value,dict):return None
    root=value.get('shared_root');reads=value.get('read_scope');writes=value.get('write_roots')
    if not isinstance(root,str) or not root or len(root)>4096:return None
    if reads not in ('os_permissions','shared_root'):return None
    if not isinstance(writes,list) or len(writes)>64 or any(not isinstance(p,str) or not p or len(p)>4096 for p in writes):return None
    supported=value.get('exec_supported')
    if type(supported)is not bool:return None
    # This protocol version has no directory-isolated execution mode.
    result={'shared_root':root,'read_scope':reads,'read_roots':[root] if reads=='shared_root' else None,
            'write_roots':list(writes),'write_scope':'file_interfaces',
            'exec_supported':supported,'exec_scope':'process_account_permissions' if supported else 'unsupported',
            'exec_directory_restricted':False}
    for key in ('exec_shell','system'):
        item=value.get(key)
        if isinstance(item,str) and 0<len(item)<=128:result[key]=item
    return result
