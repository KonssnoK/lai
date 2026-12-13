"""Install verified Windows llama.cpp binaries and selected GGUF files."""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parent


def metadata(url):
    with urllib.request.urlopen(url, timeout=40) as response:
        return json.load(response)


def download(url, path, digest):
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(path.suffix + '.part')
    if not path.exists():
        print('Downloading', path, flush=True)
        subprocess.run(['curl.exe', '-fsSL', '--retry', '4', '--speed-time', '60',
                        '--speed-limit', '1000', '-C', '-', '-o', partial, url], check=True)
    source = path if path.exists() else partial
    with source.open('rb') as f:
        if hashlib.file_digest(f, 'sha256').hexdigest() != digest:
            raise ValueError(f'Bad checksum: {source}')
    if source == partial:
        partial.replace(path)
    print('Verified', path, flush=True)


def install(name):
    if name=='qwen4-lora':
        import qwen4_lora
        return qwen4_lora.install(ROOT,download)
    if name == 'engine':
        releases = metadata('https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=10')
        release = next(r for r in releases if re.fullmatch(r'b\d+', r['tag_name']) and r['assets'])
        assets = [a for a in release['assets'] if re.search('win.*cuda.*13.*x64|win.*x64.*cuda.*13', a['name'])]
        print(release['tag_name'], [a['name'] for a in assets] or [a['name'] for a in release['assets']],flush=True)
        assert len(assets) == 2
        for asset in assets:
            path = ROOT / 'runtime' / asset['name']
            download(asset['browser_download_url'], path, asset['digest'].split(':')[1])
            with zipfile.ZipFile(path) as archive:
                archive.extractall(ROOT/'runtime/bin')
        return
    model, quant = name.split(':')
    repo = 'unsloth/' + model + '-GGUF'
    info = metadata(f'https://huggingface.co/api/models/{repo}?blobs=true')
    if quant=='mmproj':
        key='mmproj-F16.gguf'
        item=next(f for f in info['siblings'] if f['rfilename']==key)
        download(f"https://huggingface.co/{repo}/resolve/{info['sha']}/{key}",
                 ROOT/'models'/f'{model}-{key}', item['lfs']['sha256'])
        return
    files = [f for f in info['siblings'] if re.fullmatch(
        f'({quant}/)?{model}-{quant}(-[0-9]+-of-[0-9]+)?[.]gguf', f['rfilename'], re.I)]
    if not files:
        raise ValueError([f['rfilename'] for f in info['siblings'] if quant in f['rfilename']])
    for f in files:
        key = f['rfilename']
        download(f"https://huggingface.co/{repo}/resolve/{info['sha']}/{key}",
                 ROOT / 'models' / Path(key).name, f['lfs']['sha256'])


if __name__ == '__main__':
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        futures = [pool.submit(install, name) for name in sys.argv[1:]]
        for future in concurrent.futures.as_completed(futures):
            if future.exception():
                print(repr(future.exception()), flush=True)
    sys.exit(int(any(f.exception() for f in futures)))
