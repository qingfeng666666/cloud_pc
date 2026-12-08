"""Bounded UTF-8 tools executed on the slave, never through a shell."""
import base64
import fnmatch
import hashlib
import os
import stat
import tempfile
import threading
import time

CAPABILITY = 'native_file_tools_v1'
OPERATIONS = frozenset('file.read file.write file.edit file.glob file.grep file.read_image'.split())
MAX_BYTES = 8 * 1024 * 1024
_lock = threading.RLock()


def _bytes(path):
    with open(path, 'rb') as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('File exceeds 8 MiB tool limit; use binary transfer')
    return data


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _integer(p, key, default, low, high):
    value = p.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise ValueError('%s must be %s..%s' % (key, low, high))
    return value


def execute(files, operation, p):
    if operation not in OPERATIONS:
        raise ValueError('Unsupported native file operation')
    path = p.get('file_path', p.get('path', '.'))
    if not isinstance(path, str) or not path or len(path) > 4096:
        raise ValueError('Invalid file path')
    with _lock:
        if operation in ('file.glob', 'file.grep'):
            return _search(files, operation, path, p)
        target = files._read_path(path)
        if operation == 'file.read_image':
            raw = _bytes(target)
            if raw.startswith(b'\x89PNG\r\n\x1a\n'): mime = 'image/png'
            elif raw.startswith(b'\xff\xd8\xff'): mime = 'image/jpeg'
            elif raw[:6] in (b'GIF87a', b'GIF89a'): mime = 'image/gif'
            elif raw[:4] == b'RIFF' and raw[8:12] == b'WEBP': mime = 'image/webp'
            else: raise ValueError('Only PNG/JPEG/GIF/WebP images supported')
            return {'path': path, 'media_type': mime, 'data': base64.b64encode(raw).decode('ascii')}
        if operation == 'file.read':
            raw = _bytes(target)
            text = raw.decode('utf-8-sig', errors='strict')
            if '\0' in text: raise ValueError('Not a UTF-8 text file')
            start = _integer(p, 'offset', 1, 1, 10000000)
            limit = _integer(p, 'limit', 200, 1, 2000)
            lines = text.splitlines(keepends=True)
            chosen = lines[start - 1:start - 1 + limit]
            size = 0; result = []
            for line in chosen:
                if len(line) > 60000: raise ValueError('Line exceeds output limit; use binary transfer')
                if size + len(line) > 60000: break
                result.append(line); size += len(line)
            end = start - 1 + len(result)
            return {'path': path, 'sha256': _hash(raw), 'encoding': 'utf-8-sig' if raw.startswith(b'\xef\xbb\xbf') else 'utf-8',
                    'offset': start, 'lines': [{'line': start+i, 'text': line} for i,line in enumerate(result)],
                    'total_lines': len(lines), 'has_more': end < len(lines),
                    'next_offset': end+1 if end < len(lines) else None}
        # All mutations remain subject to the slave's existing write-roots policy.
        target = files._mutation_path(path)
        if os.path.islink(target): raise ValueError('Refuse to replace a symbolic link')
        exists = os.path.exists(target)
        old = _bytes(target) if exists else None
        expected = p.get('expected_sha256')
        if exists and (not isinstance(expected, str) or expected != _hash(old)):
            raise ValueError('FILE_CHANGED: read file first and supply its current raw-byte sha256')
        if not exists and expected: raise ValueError('FILE_CHANGED: expected file no longer exists')
        if operation == 'file.edit':
            if old is None: raise FileNotFoundError(path)
            before = p.get('old_string'); after = p.get('new_string')
            if not isinstance(before, str) or not before or not isinstance(after, str):
                raise ValueError('old_string must be nonempty and new_string must be text')
            text = old.decode('utf-8-sig', errors='strict')
            count = text.count(before)
            if type(p.get('replace_all', False)) is not bool: raise ValueError('replace_all must be boolean')
            if not count or (not p.get('replace_all', False) and count != 1):
                raise ValueError('MATCH_COUNT: expected one match, found %s' % count)
            data = text.replace(before, after).encode('utf-8')
            if old.startswith(b'\xef\xbb\xbf'): data = b'\xef\xbb\xbf' + data
        else:
            text = p.get('content')
            if not isinstance(text, str): raise ValueError('content must be text')
            data = text.encode('utf-8')
        if len(data) > MAX_BYTES: raise ValueError('Content exceeds 8 MiB')
        parent = os.path.dirname(target)
        fd, temp = tempfile.mkstemp(prefix='.cloud_edit_', dir=parent)
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(data); f.flush(); os.fsync(f.fileno())
            if exists: os.chmod(temp, stat.S_IMODE(os.stat(target).st_mode))
            # Detect external edits and path changes before committing. No automatic retry.
            if files._mutation_path(path) != target or os.path.islink(target): raise ValueError('PATH_CHANGED')
            if (os.path.exists(target) != exists or (exists and _bytes(target) != old)):
                raise ValueError('FILE_CHANGED: refuse overwrite')
            os.replace(temp, target)
        finally:
            if os.path.exists(temp): os.remove(temp)
        return {'path': path, 'size': len(data), 'sha256': _hash(data), 'written': True,
                **({'replacements': count} if operation == 'file.edit' else {})}


def _search(files, operation, path, p):
    root = files._read_path(path)
    pattern = p.get('pattern')
    if not isinstance(pattern, str) or not pattern or len(pattern) > 1024: raise ValueError('Invalid pattern')
    limit = _integer(p, 'limit', 100, 1, 250)
    result = []; scanned = 0; skipped = 0; deadline = time.monotonic() + 3
    def candidates():
        if os.path.isfile(root): yield root; return
        if not os.path.isdir(root): raise FileNotFoundError(path)
        for directory, dirs, names in os.walk(root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(directory,d)))
            for name in sorted(names): yield os.path.join(directory,name)
    truncated = False
    for file in candidates():
        scanned += 1
        if scanned > 5000 or time.monotonic() > deadline:
            truncated = True; break
        rel = os.path.relpath(file, root).replace('\\','/')
        match = fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(os.path.basename(file), pattern)
        if operation == 'file.glob':
            if match: result.append({'path': file})
        else:
            include = p.get('include', '*')
            if not fnmatch.fnmatch(os.path.basename(file), include): continue
            try:
                text = _bytes(file).decode('utf-8-sig', errors='strict')
                if '\0' in text: skipped += 1; continue
            except (OSError, UnicodeError, ValueError): skipped += 1; continue
            for i, line in enumerate(text.splitlines()):
                if pattern in line:
                    result.append({'path': file, 'line': i+1, 'text': line[:2000], 'line_truncated': len(line)>2000})
                    if len(result) >= limit: break
        if len(result) >= limit: truncated = True; break
    return {'matches': result, 'truncated': truncated, 'scanned': scanned, 'skipped': skipped,
            'search_mode': 'glob' if operation == 'file.glob' else 'literal'}
