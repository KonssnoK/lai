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
        steps=list(commands(client,ROOT,args.replace,args.compat))
        if args.dry_run:
            for command in steps:
                print(subprocess.list2cmdline(command))
            continue
        exe=shutil.which(steps[-1][0])
        if not exe:
            parser.error(f'{steps[-1][0]} missing from PATH')

        def run(command,exe=exe):
            return subprocess.run([exe,*command[1:]],cwd=ROOT,capture_output=True,
                                  text=True,encoding='utf8',errors='replace')

        current=run(steps[-1])
        if current.returncode==0 and not args.replace:
            output=current.stdout.replace('\\','/').lower()
            if all(p.replace('\\','/').lower() in output for p in steps[-2][-2:]):
                print(f'{client}: lai already registered')
                continue
            parser.error(f'{client}: lai already exists. Review the entry and use --replace to change it.')
        if args.replace and current.returncode:
            steps=steps[1:]
        for command in steps:
            result=run(command)
            if result.returncode:
                if 'already exists' in (result.stdout+result.stderr).lower():
                    parser.error(f'{client}: lai already exists. Review the entry and use --replace to change it.')
                parser.error(f'{client}: MCP registration failed. Check {client} mcp get lai and CLI settings.')
        print(f'{client}: lai registered')


if __name__ == '__main__':
    main()
