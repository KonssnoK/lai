"""Register this checkout from any working directory, including after relocation."""
import argparse
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parent


def commands(client, root, replace=False, compatibility=False):
    target = [str(root/'.venv/Scripts/python.exe'),str(root/'lai.py')]
    if client == 'codex':
        cli = ['codex.cmd']
        if compatibility:
            cli += ['-c','service_tier=fast']
        scope = []
    else:
        cli = ['claude.cmd']
        scope = ['--scope','user']
    if replace:
        yield cli + ['mcp','remove',*scope,'lai']
    yield cli + ['mcp','add',*scope,'lai','--',*target]
    yield cli + ['mcp','get','lai']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('client',choices=['codex','claude','both'])
    parser.add_argument('--replace',action='store_true',help='Remove an existing lai entry before adding it')
    parser.add_argument('--compat',action='store_true',help='Override service_tier for older Codex CLI invocations')
    parser.add_argument('--dry-run',action='store_true')
    args = parser.parse_args()
    if not (ROOT/'.venv/Scripts/python.exe').is_file() and not args.dry_run:
        parser.error('Create .venv in the LAI checkout first.')
    clients = ['codex','claude'] if args.client=='both' else [args.client]
    for client in clients:
        for command in commands(client,ROOT,args.replace,args.compat):
            if args.dry_run:
                print(subprocess.list2cmdline(command))
                continue
            exe = shutil.which(command[0])
            if not exe:
                parser.error(f'{command[0]} missing from PATH')
            subprocess.run([exe,*command[1:]],check=True,cwd=ROOT)


if __name__ == '__main__':
    main()
