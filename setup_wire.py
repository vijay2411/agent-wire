"""Install the two commands and shared Agent Wire skill without elevated privileges."""
import argparse
import os
import shutil
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent
HOME = Path.home()
DEST = HOME/'agent-wire'
BIN = HOME/'.local/bin'
SKILL = DEST/'skills/agent-wire'
FILES = ('wire.py', 'discovery.py', 'test_discovery.py', 'receipts.py', 'bundles.py', 'README.md', 'install.sh', 'uninstall.sh',
         'setup_wire.py', 'test_wire.py', 'test_install.py', 'skills/agent-wire/SKILL.md',
         'skills/agent-wire/agents/openai.yaml')
EXECUTABLE = ('wire.py','install.sh','uninstall.sh')


def locations():
    for name in ('claude-queue', 'codex-queue'):
        yield BIN/name, DEST/'wire.py'
    for key, default in [('CODEX_HOME','.codex'), ('CLAUDE_CONFIG_DIR','.claude')]:
        config = Path(os.environ.get(key) or HOME/default).expanduser()
        if not config.is_absolute():
            raise ValueError(f'{key} must be absolute')
        yield config/'skills/agent-wire', SKILL


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['install','uninstall'])
    action = parser.parse_args().action
    if sys.version_info < (3,9) or not (sys.platform.startswith('linux') or sys.platform=='darwin'):
        raise ValueError('Use Python 3.9+ on Linux or macOS')
    links = dict(locations())
    if action == 'uninstall':
        for link, target in links.items():
            if link.is_symlink() and os.readlink(link)==str(target):
                link.unlink()
                print('Unlinked',link)
        print('Project, history and file copies retained.')
        return
    if DEST.is_symlink():
        raise ValueError(f'Refusing symlinked install directory {DEST}')
    for link,target in links.items():
        if link.is_symlink() and os.readlink(link)==str(target):
            continue
        if os.path.lexists(link):
            raise ValueError(f'Existing unrelated path left untouched: {link}')
    for name in FILES:
        if not (SOURCE/name).is_file():
            raise ValueError(f'Missing package file {name}')
    if SOURCE != DEST and DEST.exists():
        for name in FILES:
            if not (DEST/name).is_file() or (DEST/name).read_bytes() != (SOURCE/name).read_bytes():
                raise ValueError(f'{DEST} already exists with different files. Back it up before installing.')
    created = []
    try:
        if not DEST.exists():
            DEST.mkdir(mode=0o700)
            for name in FILES:
                target = DEST/name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(SOURCE/name,target)
        DEST.chmod(0o700)
        for name in FILES:
            (DEST/name).chmod(0o700 if name in EXECUTABLE else 0o600)
        for link,target in links.items():
            link.parent.mkdir(parents=True,exist_ok=True)
            if not link.is_symlink():
                link.symlink_to(target)
                created.append(link)
            print('Ready',link)
    except Exception:
        for link in created:
            if link.is_symlink() and os.readlink(link)==str(links[link]):
                link.unlink()
        raise
    for name in ('codex','claude'):
        if not shutil.which(name):
            print(f'Warning: {name} CLI missing from PATH. Install and sign in before messaging.')
    if str(BIN) not in os.environ.get('PATH','').split(os.pathsep):
        print('For short command names add this to your shell profile:')
        print('export PATH="$HOME/.local/bin:$PATH"')
    print('Agent Wire installed. Start fresh sessions for skill discovery.')


if __name__=='__main__':
    try:
        main()
    except (ValueError,OSError) as exc:
        sys.exit(str(exc))
