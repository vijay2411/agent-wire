"""Inspect local recipient transcripts without copying their messages."""
import json
import os
import sqlite3
import time
from contextlib import closing


def is_peer_input(text, header, mid):
    import re
    if not isinstance(text,str):
        return False
    if text.startswith('[Claude peer '):
        pattern = r'\[Claude peer [a-f0-9]{8}(?: · unverified)?\] (?:Read with )?codex-queue --read ' + re.escape(mid) + r' \(agent-(?:wire|bridge)\)'
        return bool(re.fullmatch(pattern,text.strip()))
    return (text.startswith(('[Claude Code session ', '[Peer message '))
            and header + 'claude:' in text.split('\n',1)[0])


def codex_events(root, thread, marker, db, cursor=None):
    with closing(sqlite3.connect((root/'state_5.sqlite').as_uri()+'?mode=ro', uri=True)) as index:
        row = index.execute('SELECT rollout_path FROM threads WHERE id=?', (thread,)).fetchone()
    if not row:
        return 'unknown'
    header = "Peer message " + marker.decode() + " from "
    state = 'unknown'
    active = matched = None
    pending = False
    mid = marker.decode()
    # Recognize receipts already recorded by the previous release.
    ack_lines = {'WIRE_ACK ' + mid, 'BRIDGE_ACK ' + mid}
    with open(row[0], 'rb') as log:
        stat = os.fstat(log.fileno())
        identity = stat.st_dev, stat.st_ino
        if cursor is not None and cursor.get('identity') == identity and stat.st_size >= cursor['offset']:
            log.seek(cursor['offset'])
            active, matched, pending, state = cursor['state']
        for line in log:
            if not line.endswith(b'\n'):
                log.seek(-len(line), os.SEEK_CUR)
                break
            if marker not in line and not any(token in line for token in
                    (b'task_started', b'task_complete', b'turn_aborted')):
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event,dict) or not isinstance(event.get('payload'),dict):
                continue
            p = event['payload']
            if event.get('type') == 'event_msg':
                if p.get('type') == 'task_started':
                    active = p.get('turn_id')
                    if pending and active:
                        matched, pending, state = active, False, 'turn started'
                elif p.get('type') in ('task_complete', 'turn_aborted'):
                    if matched and matched == p.get('turn_id'):
                        if p['type']=='turn_aborted':
                            return 'turn interrupted'
                        stamp = event.get('timestamp')
                        if stamp:
                            with db:
                                db.execute('INSERT OR IGNORE INTO processed VALUES(?,?,?)',(mid,stamp,matched))
                                # Only a standalone receipt line in this turn's final response counts.
                                final = p.get('last_agent_message') or ''
                                if isinstance(final,str) and ack_lines.intersection(final.splitlines()):
                                    db.execute('INSERT OR IGNORE INTO receipts VALUES(?,?)',(mid,stamp))
                        return 'turn completed'
                    if active == p.get('turn_id'):
                        active = None
                    pending = False
            elif (event.get('type') == 'response_item' and p.get('role') == 'user'
                  and isinstance(p.get('content'),list)
                  and any(isinstance(c,dict) and c.get('type')=='input_text'
                          and is_peer_input(c.get('text'),header,mid)
                          for c in p.get('content',[]))):
                matched = active
                pending = not active
                state = 'turn started' if matched else 'delivered'
        if cursor is not None:
            cursor.update(identity=identity, offset=log.tell(), state=(active,matched,pending,state))
    return state


def claude_envelope(content, marker):
    if not isinstance(content, str):
        return False
    lines = content.removeprefix('Another Claude session sent a message:\n').splitlines()
    if len(lines) < 2 or not lines[0].startswith('<cross-session-message from="codex:'):
        return False
    origin = lines[0].split('"')[1]
    return (lines[1].startswith(('[Codex session ', '[Peer message '))
            and 'Peer message ' + marker.decode() + ' from ' + origin + '.' in lines[1])


def claude_events(root, thread, marker, tail_only=False, cursor=None):
    state = 'unknown'
    for path in (root/'projects').glob('*/'+thread+'.jsonl'):
        with path.open('rb') as log:
            stat = os.fstat(log.fileno())
            identity = (stat.st_dev,stat.st_ino)
            previous = cursor.get(path) if cursor is not None else None
            if previous and previous[0]==identity and previous[1]<=stat.st_size:
                if previous[2]=='delivered':
                    return 'delivered'
                log.seek(previous[1])
                if previous[2]=='queued':
                    state='queued'
            elif tail_only:
                log.seek(max(0, stat.st_size - 262144))
            for line in log:
                if cursor is not None and not line.endswith(b'\n'):
                    log.seek(-len(line),os.SEEK_CUR)
                    break
                if marker not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                attachment = event.get('attachment')
                if (event.get('type')=='attachment' and isinstance(attachment,dict)
                        and attachment.get('type')=='queued_command'
                        and claude_envelope(attachment.get('prompt'),marker)):
                    state='delivered'
                    break
                if event.get('type') == 'user':
                    message = event.get('message')
                    if isinstance(message, dict) and claude_envelope(message.get('content'), marker):
                        state='delivered'
                        break
                if (event.get('type') == 'queue-operation' and event.get('operation') == 'enqueue'
                        and claude_envelope(event.get('content'), marker)):
                    state = 'queued'
            if cursor is not None:
                cursor[path]=(identity,log.tell(),state)
            if state=='delivered':
                break
    return state


def lookup(db, key):
    rows = db.execute('SELECT id,target,status FROM messages WHERE id=? OR id LIKE ?',
                      (key, key+'%')).fetchall() if key and all(c in '0123456789abcdef-' for c in key) else []
    if len(rows)!=1:
        raise ValueError('Specify a unique wire message ID or prefix from --history')
    return rows[0]


def report(db, key, codex, claude, wait, as_json):
    db.execute('CREATE TABLE IF NOT EXISTS processed(id TEXT PRIMARY KEY, utc TEXT, turn_id TEXT)')
    end = time.monotonic()+wait
    mid, target, submission = lookup(db, key)
    requested = db.execute('SELECT 1 FROM requested WHERE id=?',(mid,)).fetchone()
    cursor = {}
    while True:
        kind, thread = target.split(':',1)
        processed = db.execute('SELECT utc,turn_id FROM processed WHERE id=?',(mid,)).fetchone()
        try:
            state = 'turn completed' if processed else (codex_events(codex,thread,mid.encode(),db,cursor) if kind=='codex'
                     else claude_events(claude,thread,mid.encode(),cursor=cursor))
        except (OSError, sqlite3.Error):
            state = 'transcript unavailable'
        if state == 'unknown' and submission.startswith('Queued message'):
            state = 'queued, delivery unconfirmed'
        processed = db.execute('SELECT utc,turn_id FROM processed WHERE id=?',(mid,)).fetchone()
        ack = db.execute('SELECT utc FROM receipts WHERE id=?',(mid,)).fetchone()
        if (state=='delivered' and kind=='claude' and not requested) or ack or state in ('turn completed','turn interrupted') or time.monotonic() >= end:
            break
        time.sleep(min(1,max(0,end-time.monotonic())))
    data = dict(id=mid,target=target,submission=submission,progress=state,
                processed_at=processed[0] if processed else None,
                turn_id=processed[1] if processed else None,
                acknowledged_at=ack[0] if ack else None)
    if as_json:
        print(json.dumps(data))
    else:
        print(mid, target, submission, state, sep='\n')
        if processed:
            print('Processing receipt', *processed)
        print('Acknowledged '+ack[0] if ack else 'No explicit acknowledgment', sep='\n')
