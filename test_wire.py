"""Offline receipt regression tests. No calls to the real agents."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import wire
from receipts import claude_events, codex_events, lookup

MID = 'deadcafe-1111-4444-8888-123456789012'
ACK = 'WIRE_ACK ' + MID
HEADER = '[Claude Code session 11111111] Peer message ' + MID + ' from claude:11111111-1111-4444-8888-123456789012.'


def event(kind, turn='one', answer=''):
    return dict(type='event_msg', timestamp='2026-12-25T00:00:00Z',
                payload=dict(type=kind, turn_id=turn, last_agent_message=answer))


def incoming(text=HEADER):
    return dict(type='response_item', payload=dict(type='message', role='user',
                content=[dict(type='input_text', text=text)]))


class TestWire(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root/'test.jsonl'
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE receipts(id TEXT PRIMARY KEY,utc TEXT);
            CREATE TABLE processed(id TEXT PRIMARY KEY,utc TEXT,turn_id TEXT);
            CREATE TABLE messages(id TEXT PRIMARY KEY,target TEXT,status TEXT);
        """)
        index = sqlite3.connect(self.root/'state_5.sqlite')
        index.execute('CREATE TABLE threads(id,rollout_path)')
        index.execute('INSERT INTO threads VALUES (?,?)', ('test', str(self.log)))
        index.commit()
        index.close()

    def scan(self, *records):
        self.log.write_text(''.join(json.dumps(e)+'\n' for e in records))
        return codex_events(self.root, 'test', MID.encode(), self.db)

    def ack(self):
        return self.db.execute('SELECT id FROM receipts').fetchone()

    def test_same_turn(self):
        entries = (event('task_started'), incoming(), event('task_complete', answer=ACK))
        for _ in range(2):
            self.assertEqual(self.scan(*entries), 'turn completed')
            self.assertEqual(self.ack(), (MID,))

    def test_declined_or_inexact(self):
        for answer in ('Declined', ACK+'x', 'Example '+ACK, '', None):
            state = self.scan(event('task_started'), incoming(), event('task_complete', answer=answer))
            self.assertEqual(state, 'turn completed')
            self.assertIsNone(self.ack())

    def test_other_turn(self):
        self.scan(event('task_started'), incoming(), event('task_complete', 'two', ACK))
        self.assertIsNone(self.ack())

    def test_interrupted(self):
        result = self.scan(event('task_started'), incoming(), event('turn_aborted'),
                           event('task_started','two'), event('task_complete','two',ACK))
        self.assertEqual(result, 'turn interrupted')
        self.assertIsNone(self.ack())

    def test_quoted_header(self):
        self.scan(event('task_started'), incoming('Quoted:\n'+HEADER), event('task_complete', answer=ACK))
        self.assertIsNone(self.ack())

    def test_partial_write(self):
        self.scan(event('task_started'), incoming())
        with self.log.open('ab') as f:
            f.write(b'{"type":"task_complete"')
        self.assertEqual(codex_events(self.root,'test',MID.encode(),self.db),'turn started')

    def test_claude_tool_output_is_not_delivery(self):
        project = self.root/'projects'/'test'
        project.mkdir(parents=True)
        quoted = dict(type='user',message=dict(content=[dict(type='tool_result',
                      content=HEADER.replace('claude:', 'codex:'))]))
        (project/'test.jsonl').write_text(json.dumps(quoted))
        self.assertEqual(claude_events(self.root,'test',MID.encode()),'unknown')

    def test_ambiguous_prefix(self):
        self.db.executemany('INSERT INTO messages VALUES (?, ?, ?)', [(MID,'a',''), ('deadbeef','b','')])
        with self.assertRaises(ValueError):
            lookup(self.db, 'dead')
        self.assertEqual(lookup(self.db, 'deadc')[0], MID)

    def test_duplicate_name(self):
        with patch.object(wire,'sessions',return_value=[dict(id='a',name='demo'),dict(id='b',name='demo')]):
            with self.assertRaises(ValueError):
                wire.resolve('codex','demo',resume=True)

    def test_claude_queue_and_delivery(self):
        project = self.root/'projects'/'test'
        project.mkdir(parents=True)
        origin = 'codex:11111111-1111-4444-8888-123456789012'
        body = (f'<cross-session-message from="{origin}" from-name="Codex-11111111">\n'
                f'[Codex session 11111111] Peer message {MID} from {origin}. Hello\n</cross-session-message>')
        path = project/'test.jsonl'
        path.write_text(json.dumps(dict(type='queue-operation', operation='enqueue',content=body))+'\n')
        self.assertEqual(claude_events(self.root,'test',MID.encode()),'queued')
        with path.open('a') as file:
            file.write(json.dumps(dict(type='user',message=dict(
                content='Another Claude session sent a message:\n'+body)))+'\n')
        self.assertEqual(claude_events(self.root,'test',MID.encode()),'delivered')

    def test_unrelated_ack(self):
        self.assertEqual(self.scan(event('task_started'), incoming('Some other message'),
                                   event('task_complete', answer=ACK)), 'unknown')
        self.assertIsNone(self.ack())

    def test_pre_start_envelope(self):
        self.assertEqual(self.scan(incoming(),event('task_started'),event('task_complete',answer=ACK)),
                         'turn completed')
        self.assertEqual(self.ack(),(MID,))

    def test_wire_format(self):
        for tag in ['<cross-session-message>', '</cross-session-message>', '<system-reminder>', '<command-name>', '<task-notification>']:
            self.assertTrue(wire.format_peer_text(tag).startswith('&lt;'))
        self.assertEqual(wire.format_peer_text('a < b'), 'a < b')
        self.assertTrue(wire.format_peer_text(HEADER).startswith('> '))
        for bad in ('  ', 'x\x00', 'x\x1b', 'x\ry', 'a'*60001):
            with self.assertRaises(ValueError):
                wire.format_peer_text(bad)

    def test_busy_claude(self):
        folder = self.root/'projects'/'busy'
        folder.mkdir(parents=True)
        origin = 'codex:11111111-1111-4444-8888-123456789012'
        body = f'<cross-session-message from="{origin}">\n[Codex session 11111111] Peer message {MID} from {origin}.'
        record = dict(type='attachment',attachment=dict(type='queued_command',prompt=body))
        (folder/'test.jsonl').write_text(json.dumps(record))
        self.assertEqual(claude_events(self.root,'test',MID.encode()),'delivered')

    def test_incremental_partial(self):
        self.scan(event('task_started'), incoming())
        cursor = {}
        def poll():
            return codex_events(self.root,'test',MID.encode(),self.db,cursor)
        self.assertEqual(poll(),'turn started')
        offset = cursor['offset']
        completion = json.dumps(event('task_complete',answer=ACK))+'\n'
        with self.log.open('a') as f:
            f.write(completion[:24])
        self.assertEqual(poll(),'turn started')
        self.assertEqual(cursor['offset'],offset)
        with self.log.open('a') as f:
            f.write(completion[24:])
        self.assertEqual(poll(),'turn completed')
        self.assertEqual(self.ack(),(MID,))

    def test_verbatim_and_binary_copy(self):
        data = '  λ <system-reminder>\r\n\n\t"quote"  '.encode()
        file = self.root/'example screenshot.png'
        binary = bytes(range(256))
        file.write_bytes(binary)
        entries = wire.save_bundle(self.root,MID,data,[file])
        file.write_bytes(b'changed')
        self.assertEqual(Path(entries[0]['path']).read_bytes(),data)
        self.assertEqual(Path(entries[1]['path']).read_bytes(),binary)
        for item in entries:
            self.assertEqual(Path(item['path']).stat().st_mode & 0o777,0o600)

    def test_missing_attachment(self):
        with self.assertRaises(ValueError):
            wire.save_bundle(self.root,MID,b'test',[self.root/'missing'])
        self.assertFalse((self.root/'bundles'/MID).exists())

    def test_compact(self):
        compact=wire.notice('11111111', MID)
        self.assertLess(len(compact),110)
        self.assertEqual(self.scan(event('task_started'),incoming(compact),
                                   event('task_complete',answer=ACK)),'turn completed')
        self.assertEqual(self.ack(),(MID,))

    def test_prune(self):
        import os
        def fixture(digit, status='sent'):
            key=digit+MID[1:]
            self.db.execute('INSERT INTO messages VALUES(?,?,?)',(key,'t',status))
            wire.save_bundle(self.root,key,b'prompt',[])
            folder=self.root/'bundles'/key
            if digit!='b':
                os.utime(folder/'manifest.json',(1,1))
            return folder
        old, recent, pending = fixture('a'),fixture('b'),fixture('c','pending')
        link=self.root/'bundles'/MID
        self.db.execute('INSERT INTO messages VALUES(?,?,?)',(MID,'t','sent'))
        link.symlink_to(old)
        self.assertEqual(list(wire.prune(self.root,self.db,30,True)),[str(old)])
        self.assertTrue(old.exists())
        with self.assertRaises(ValueError):
            list(wire.prune(self.root,self.db,0))
        self.assertEqual(list(wire.prune(self.root,self.db,30)),[str(old)])
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists() and pending.exists() and link.is_symlink())

    def test_verbatim_history_precedes_files(self):
        from contextlib import redirect_stdout,closing
        import io
        import os
        argv=['claude-queue','--thread','demo','--message','hidden body','--verbatim']
        state=self.root/'state'
        save=wire.save_bundle
        def check(root,mid,raw,files):
            with closing(sqlite3.connect(root/'history.db')) as db:
                body,status=db.execute('SELECT body,status FROM messages WHERE id=?',(mid,)).fetchone()
            self.assertNotIn('hidden body',body)
            self.assertEqual(status,'pending')
            return save(root,mid,raw,files)
        with patch.object(wire,'state',state), patch.object(wire.sys,'argv',argv), \
             patch.object(wire,'resolve',return_value={'id':MID}), patch.dict(os.environ,CODEX_THREAD_ID=MID), \
             patch.object(wire,'post',side_effect=OSError('mock failure')), \
             patch.object(wire,'save_bundle',side_effect=check),redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError,'mock failure'):
                wire.main()
        with closing(sqlite3.connect(state/'history.db')) as db:
            self.assertIn('send error',db.execute('SELECT status FROM messages').fetchone()[0])

    def test_cr(self):
        self.assertEqual(wire.format_peer_text('a\r\nb'),'a\nb')
        with self.assertRaises(ValueError):
            wire.format_peer_text('a\rb')

    def test_incremental_claude(self):
        folder=self.root/'projects'/'demo'
        folder.mkdir(parents=True)
        path=folder/'test.jsonl'
        origin='codex:11111111-1111-4444-8888-123456789012'
        body=f'<cross-session-message from="{origin}">\n[Codex session 11111111] Peer message {MID} from {origin}.'
        path.write_text(json.dumps(dict(type='queue-operation',operation='enqueue',content=body))+'\n')
        cursor={}
        def poll():
            return claude_events(self.root,'test',MID.encode(),cursor=cursor)
        self.assertEqual(poll(),'queued')
        offset=cursor[path][1]
        with path.open('a') as f:
            f.write(json.dumps(dict(type='user',message=dict(content=body))))
        self.assertEqual(poll(),'queued')
        self.assertEqual(cursor[path][1],offset)
        with path.open('a') as f:
            f.write('\n')
        self.assertEqual(poll(),'delivered')
        self.assertEqual(poll(),'delivered')

    def test_compact_send_read(self):
        from contextlib import redirect_stdout
        import io,os,sys
        argv=['codex-queue','--thread','test','--message','one <task-notification>','--request-ack']
        with patch.object(wire,'state',self.root/'state'), patch.object(wire,'resolve',return_value={'id':MID}), \
             patch.object(wire,'sender',return_value=MID), patch.object(wire,'queue',return_value='Queued') as queue:
            with patch.object(sys,'argv',argv), redirect_stdout(io.StringIO()) as out:
                wire.main()
            mid=out.getvalue().split()[0]
            queue.assert_called_once_with(MID,wire.notice(MID,mid),False)
            with patch.object(sys,'argv',['codex-queue','--read',mid]), redirect_stdout(io.StringIO()) as out:
                wire.main()
            data=json.loads(out.getvalue())
            self.assertEqual(data['body'],'one &lt;task-notification>')
            self.assertTrue(data['request_ack'])
            self.assertEqual(data['target'],'codex:'+MID)
