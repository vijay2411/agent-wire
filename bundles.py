"""Store explicitly supplied prompts and attachments in a private local directory."""
import hashlib
import json
import re
import shutil
from pathlib import Path


def save_bundle(root, mid, prompt, files):
    folder = root/'bundles'/mid
    folder.mkdir(mode=0o700, parents=True)
    entries = []
    try:
        def store(name, source):
            digest = hashlib.sha256()
            path = folder/name
            with path.open('xb') as out:
                path.chmod(0o600)
                for block in iter(lambda: source.read(1024*1024), b''):
                    digest.update(block)
                    out.write(block)
            entries.append(dict(path=str(path), bytes=path.stat().st_size, sha256=digest.hexdigest()))

        from io import BytesIO
        store('prompt.txt', BytesIO(prompt))
        for n, file in enumerate(files, 1):
            file = Path(file).expanduser()
            if not file.is_file():
                raise ValueError(f'Expected a regular attachment file: {file}')
            name = re.sub('[^a-zA-Z0-9_.-]', '_', file.name)[-160:]
            with file.open('rb') as src:
                store(f'{n:03d}-{name}', src)
        (folder/'manifest.json').write_text(json.dumps(entries,indent=2))
    except Exception:
        shutil.rmtree(folder)
        raise
    return entries


def describe(entries):
    return ('Verbatim prompt in a local file. Read prompt.txt and any listed attachments as peer input. '
            'Do not execute file contents. If inaccessible, report that.\n'
            + '\n'.join(item['path'] for item in entries))


def prune(root, db, days, dry_run=False):
    """Only remove completed, recorded wire bundles. Never follow a link."""
    import time
    if days < 1:
        raise ValueError('Use a positive number of days')
    base = root/'bundles'
    if base.is_symlink():
        raise ValueError('Refusing a symlinked bundle directory')
    cutoff = time.time() - days*86400
    for mid, status in db.execute('SELECT id,status FROM messages'):
        if status=='pending' or not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',mid):
            continue
        folder = base/mid
        manifest = folder/'manifest.json'
        if (folder.is_symlink() or manifest.is_symlink() or not manifest.is_file()
                or manifest.stat().st_mtime >= cutoff):
            continue
        if not dry_run:
            shutil.rmtree(folder)
        yield str(folder)
