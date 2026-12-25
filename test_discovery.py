"""Offline tests. No real Codex session receives messages."""
import contextlib
import io
import json
import socket
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import discovery
import wire

MAIN = '11111111-1111-4111-8111-111111111111'
OTHER = '22222222-2222-4222-8222-222222222222'


def thread(tid, source='cli', status='idle', **fields):
    return dict(id=tid, name='example', cwd='/example', source=source,
                status={'type':status}, canAcceptDirectInput=True, **fields)


def snapshot(*threads):
    client = Mock()
    client.call.side_effect = [{'data':[t['id'] for t in threads]}] + [
        {'thread':t} for t in threads]
    return discovery.loaded(client)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.live = snapshot(thread(MAIN), thread(OTHER,'exec','active'))

    def test_pagination_and_flags(self):
        client=Mock()
        first=thread(MAIN,'vscode','active')
        first['status']['activeFlags']=['waitingOnUserInput']
        client.call.side_effect=[{'data':[MAIN],'nextCursor':'next'}, {'thread':first},
                                 {'data':[OTHER]}, {'thread':thread(OTHER,'exec',parentThreadId=MAIN)}]
        rows=discovery.loaded(client)
        self.assertEqual(rows[MAIN]['status'],'waitingOnUserInput')
        self.assertEqual(rows[MAIN]['kind'],'interactive')
        self.assertEqual(rows[OTHER]['kind'],'subagent')
        self.assertEqual([c.args[0] for c in client.call.call_args_list],
                         ['thread/loaded/list','thread/read']*2)
        self.assertEqual(client.call.call_args_list[2].args[1],{'cursor':'next'})
        self.assertFalse(client.call.call_args_list[1].args[1]['includeTurns'])

    def test_source_types(self):
        for source in ({'subAgent':{}},{'subagent':{}},'subAgentReview'):
            self.assertEqual(discovery.kind(source),'subagent')
        self.assertEqual(discovery.kind('unknown'),'unknown')
        self.assertEqual(discovery.kind('exec'),'background')
        self.assertEqual(discovery.kind('cli'),'interactive')

    def test_list_views(self):
        saved=[dict(id=MAIN,kind='interactive'),dict(id='old',kind='subagent')]
        with patch.object(wire,'discover',return_value=self.live),patch.object(wire,'sessions',return_value=saved):
            self.assertEqual([x['id'] for x in wire.codex_list('interactive')],[MAIN])
            self.assertEqual([x['id'] for x in wire.codex_list('background')],[OTHER])
            self.assertEqual(wire.codex_list('subagent'),[])
            self.assertEqual([x['status'] for x in wire.codex_list('all')],['idle','active','notLoaded'])

    def test_unavailable(self):
        with patch.object(wire,'discover',side_effect=ValueError('offline')), \
             patch.object(wire,'sessions',return_value=[dict(id=MAIN,kind='interactive')]):
            with self.assertRaisesRegex(ValueError,'offline'):
                wire.codex_list('interactive')
            with self.assertRaisesRegex(ValueError,'offline'):
                wire.resolve('codex',MAIN)
            with contextlib.redirect_stderr(io.StringIO()) as log:
                self.assertEqual(wire.codex_list('all')[0]['status'],'unknown')
            self.assertIn('offline',log.getvalue())

    def test_no_daemon_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError,'live discovery unavailable'):
                discovery.discover(Path(tmp),wire.peer_identity)
            self.assertEqual(list(Path(tmp).iterdir()),[])

    def test_thread_unloads(self):
        self.assertEqual(snapshot(thread(MAIN,status='notLoaded')),{})
        with patch.object(wire,'discover',return_value={}), patch.object(wire,'queue') as send:
            with self.assertRaisesRegex(ValueError,'No matching loaded'):
                wire.resolve('codex',MAIN)
            send.assert_not_called()

    def test_name_resolution(self):
        with patch.object(wire,'discover',return_value=self.live):
            self.assertEqual(wire.resolve('codex','example')['id'],MAIN)
            self.assertEqual(wire.resolve('codex',OTHER)['kind'],'background')
            self.live[OTHER]['kind']='interactive'
            with self.assertRaisesRegex(ValueError,'2 matches'):
                wire.resolve('codex','example')
            self.live[OTHER]['canAcceptDirectInput']=False
            with self.assertRaisesRegex(ValueError,'cannot accept'):
                wire.resolve('codex',OTHER)

    def test_delivery_policy(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(wire,'state',Path(tmp)), \
             patch.object(wire,'sender',return_value=OTHER), patch.object(wire,'discover',return_value={}) as live, \
             patch.object(wire,'sessions',return_value=[dict(id=MAIN,name='example')]), \
             patch.object(wire.subprocess,'run',return_value=Mock(returncode=0,stdout='Queued',stderr='')) as run, \
             patch.object(wire.sys,'argv',['codex-queue','--thread',MAIN,'--message','test']) as args, \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError,'No matching loaded'):
                wire.main()
            run.assert_not_called()
            live.return_value=self.live
            wire.main()
            self.assertNotIn('--resume',run.call_args.args[0])
            live.return_value={}
            args.append('--resume')
            wire.main()
            self.assertIn('--resume',run.call_args.args[0])

    def test_frame_handling(self):
        left,right=socket.socketpair()
        with left,right,contextlib.closing(discovery.AppServer(left)) as client:
            data=json.dumps({'name':'x'*200}).encode()
            right.sendall(b'\x01\x01'+data[:1]+b'\x89\x01!'+b'\x80\x7e'+struct.pack('!H',len(data)-1)+data[1:])
            self.assertEqual(client._receive(),json.loads(data))
            self.assertEqual(right.recv(2),b'\x8a\x81')

    def test_bad_upgrade(self):
        left,right=socket.socketpair()
        with left,right,contextlib.closing(discovery.AppServer(left)) as client:
            right.sendall(b'HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: wrong\r\n\r\n')
            with self.assertRaisesRegex(ValueError,'Invalid Codex'):
                client.initialize()
