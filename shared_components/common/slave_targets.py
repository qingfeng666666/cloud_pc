"""Human-editable logical devices and ordered IPv4 connection candidates."""
import ipaddress


def endpoint(value, port=9527):
    if isinstance(value,str):
        host,sep,text=value.strip().partition(':')
        if sep:
            try:port=int(text)
            except ValueError:raise ValueError('从机端口无效')
        route={'host':host,'port':port}
    elif isinstance(value,dict):
        unknown=set(value)-{'host','port','via'}
        if unknown:raise ValueError('未知候选地址字段：'+','.join(sorted(unknown)))
        route=dict(value);route.setdefault('port',port)
    else:raise ValueError('候选地址必须是IP字符串或对象')
    if not isinstance(route.get('host'),str):raise ValueError('从机地址必须是IPv4字符串')
    try:route['host']=str(ipaddress.IPv4Address(route.get('host')))
    except (ValueError,TypeError):raise ValueError('从机地址必须是有效IPv4')
    if type(route['port']) is not int or not 1<=route['port']<=65535:raise ValueError('从机端口应为1至65535')
    if 'via' in route and (not isinstance(route['via'],str) or not route['via'].strip()):raise ValueError('via必须是中转从机名称')
    return route


def normalize_targets(entries):
    if not isinstance(entries,list):raise ValueError('slaves必须是数组')
    targets=[];names=set()
    for entry in entries:
        if isinstance(entry,str):
            route=endpoint(entry);name=f"{route['host']}:{route['port']}";routes=[route];named=False
        elif isinstance(entry,dict):
            unknown=set(entry)-{'name','host','port','ips'}
            if unknown:raise ValueError('未知从机配置字段：'+','.join(sorted(unknown)))
            name=entry.get('name');named=True
            if not isinstance(name,str) or not name.strip() or len(name)>80:raise ValueError('从机name必须是1至80字符的唯一名称')
            if 'ips' in entry and 'host' in entry:raise ValueError('host和ips只能选一种')
            values=entry.get('ips',[{'host':entry.get('host'),'port':entry.get('port',9527)}])
            if not isinstance(values,list) or not 1<=len(values)<=16:raise ValueError('ips必须包含1至16个候选地址')
            routes=[endpoint(v,entry.get('port',9527)) for v in values]
            if len({(r['host'],r['port'],r.get('via')) for r in routes})!=len(routes):raise ValueError('同一从机的候选地址重复')
        else:raise ValueError('slaves条目必须是地址字符串或设备对象')
        if name in names:raise ValueError('从机名称重复：'+name)
        names.add(name);targets.append({'name':name,'named':named,'routes':routes,'config':entry})
    graph={t['name']:{r['via'] for r in t['routes'] if 'via' in r} for t in targets}
    def visit(name,path):
        if name in path:raise ValueError('从机中转路径存在循环')
        for parent in graph[name]:
            if parent not in graph:raise ValueError('via引用的从机不存在：'+parent)
            visit(parent,path|{name})
    for name in graph:visit(name,set())
    return targets
