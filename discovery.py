"""Read-only discovery through the running local Codex app server."""
import base64
import hashlib
import json
import os
import socket
import struct
import time
from contextlib import closing


class AppServer:
    """Minimal JSON-RPC client for Codex's local WebSocket transport."""

    def __init__(self, sock):
        self.sock = sock
        self.deadline = time.monotonic() + 10
        self.seq = 0
        self.reader = sock.makefile('rb')

    def close(self):
        self.reader.close()

    def _read(self, count):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Codex discovery timed out')
        self.sock.settimeout(min(remaining, 3))
        data = self.reader.read(count)
        if len(data) != count:
            raise ConnectionError('Codex closed its control socket')
        return data

    def initialize(self):
        key = base64.b64encode(os.urandom(16))
        self.sock.sendall(b'GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n'
                          b'Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n'
                          b'Sec-WebSocket-Key: ' + key + b'\r\n\r\n')
        # Keep the same reader across the upgrade so buffered frames aren't lost.
        headers = bytearray()
        while not headers.endswith(b'\r\n\r\n'):
            if len(headers) >= 16384:
                raise ValueError('Oversized WebSocket response')
            headers.extend(self._read(1))
        lines = bytes(headers).split(b'\r\n')
        fields = {k.lower(): v.strip() for k, v in
                  (line.split(b':', 1) for line in lines[1:] if b':' in line)}
        accept = base64.b64encode(hashlib.sha1(key+b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest())
        if lines[0].split()[1:2] != [b'101'] or fields.get(b'sec-websocket-accept') != accept:
            raise ValueError('Invalid Codex WebSocket upgrade')
        self.call('initialize', {'clientInfo': {'name':'agent_wire','version':'1.0'}})
        self._send(1, b'{"method":"initialized","params":{}}')

    def _send(self, opcode, data):
        mask = os.urandom(4)
        size = len(data)
        length = bytes([128+size]) if size < 126 else struct.pack('!BH', 254, size)
        self.sock.sendall(bytes([128+opcode]) + length + mask +
                          bytes(b ^ mask[i%4] for i,b in enumerate(data)))

    def _receive(self):
        message = bytearray()
        while True:
            head, size = self._read(2)
            if head & 0x70 or size & 128:
                raise ValueError('Invalid WebSocket frame')
            opcode = head & 15
            if size >= 126:
                size = int.from_bytes(self._read(2 if size == 126 else 8), 'big')
            if size + len(message) > 16*1024*1024 or (opcode >= 8 and size > 125):
                raise ValueError('Oversized WebSocket frame')
            payload = self._read(size)
            if opcode == 9:
                self._send(10, payload)
                continue
            if opcode == 10:
                continue
            if opcode not in (0, 1):
                raise ConnectionError('Unexpected frame or closed Codex socket')
            message.extend(payload)
            if head & 128:
                return json.loads(message)

    def call(self, method, params):
        self.seq += 1
        self._send(1, json.dumps(dict(id=self.seq,method=method,params=params)).encode())
        while True:
            reply = self._receive()
            if reply.get('id') != self.seq or 'method' in reply:
                continue
            if 'error' in reply:
                raise ValueError(f"{method}: {reply['error'].get('message','request failed')}")
            return reply['result']


def kind(source, parent=None):
    if parent or (isinstance(source,dict) and any(k.lower()=='subagent' for k in source)):
        return 'subagent'
    if isinstance(source,str):
        if source.lower().startswith('subagent'):
            return 'subagent'
        if source in ('cli','vscode'):
            return 'interactive'
        if source in ('exec','appServer','app_server'):
            return 'background'
    return 'unknown'


def loaded(client):
    cursor = None
    seen = set()
    result = {}
    while True:
        page = client.call('thread/loaded/list', {'cursor':cursor} if cursor else {})
        for tid in page['data']:
            t = client.call('thread/read', {'threadId':tid, 'includeTurns':False})['thread']
            if t['id'] != tid:
                raise ValueError('Unexpected thread ID')
            runtime = t['status']
            status = runtime['type']
            if status == 'notLoaded':
                continue
            flags = runtime.get('activeFlags') or []
            result[tid] = dict(id=tid, name=t.get('name'), cwd=t.get('cwd',''),
                               kind=kind(t.get('source'), t.get('parentThreadId')),
                               status=','.join(flags) if flags else status,
                               canAcceptDirectInput=t.get('canAcceptDirectInput'))
        cursor = page.get('nextCursor')
        if not cursor:
            return result
        if cursor in seen:
            raise ValueError('Repeated Codex discovery cursor')
        seen.add(cursor)


def discover(root, peer_identity):
    path = root/'app-server-control/app-server-control.sock'
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(3)
            sock.connect(str(path))
            if peer_identity(sock)[1] != os.geteuid():
                raise ValueError('Unexpected Codex socket owner')
            with closing(AppServer(sock)) as client:
                client.initialize()
                return loaded(client)
    except (OSError,ValueError,KeyError,TypeError,AttributeError) as exc:
        raise ValueError(f'Codex live discovery unavailable ({exc}). '
                         'Check codex app-server daemon version or use --list --all for saved threads.') from exc
