"""Preserve shell text; parse a prefix only for policy checks and display."""
import re
import base64
import os
import shlex


def execution_spec(command, args=None, windows=None):
    """Select the slave's shell without reinterpreting the command on the host."""
    shell_prefix(command)
    args = args or []
    if windows is None:
        windows = os.name == 'nt'
    if windows:
        # Legacy executable+args requests use PowerShell literal arguments.
        if args:
            quote = lambda value: "'" + str(value).replace("'", "''") + "'"
            command = '& ' + quote(command) + ' ' + ' '.join(quote(arg) for arg in args)
        preamble = "$ProgressPreference = 'SilentlyContinue'; [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); $OutputEncoding = [Console]::OutputEncoding; "
        encoded = base64.b64encode((preamble + command).encode('utf-16le')).decode('ascii')
        root = os.environ.get('SystemRoot', r'C:\Windows')
        executable = root + r'\System32\WindowsPowerShell\v1.0\powershell.exe'
        return [executable, '-NoLogo', '-NoProfile', '-NonInteractive', '-OutputFormat', 'Text', '-EncodedCommand', encoded], False
    suffix = ' '.join(shlex.quote(str(arg)) for arg in args)
    return command + (' ' + suffix if suffix else ''), True


def shell_prefix(command):
    if not isinstance(command, str) or not command.strip() or '\0' in command:
        raise ValueError('cmd must be a non-empty string without NUL')
    match = re.match(r'''^\s*(?:"([^"]+)"|'([^']+)'|([^\s]+))(.*)$''', command, re.S)
    if not match:
        raise ValueError('Invalid shell command prefix')
    return next(value for value in match.groups()[:3] if value is not None), match.group(4).lstrip()


def shell_payload(command):
    """Legacy slaves already accept shell text in cmd when args is empty.

    Do not split/requote it: split()+list2cmdline() corrupts quoted -c scripts,
    executable paths with spaces, pipelines, redirections and empty arguments.
    """
    shell_prefix(command)
    return {'cmd': command, 'args': []}


def shell_program_name(command):
    executable, _ = shell_prefix(command)
    return executable.replace('\\', '/').rsplit('/', 1)[-1]
