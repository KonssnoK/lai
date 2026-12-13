"""Connect the installed Kilo extension to this checkout's gateway and stdio MCP."""
import argparse
import json
from pathlib import Path
import re
import secrets
import shutil
import uuid

import gateway
import lai


def load_config(text):
    # JSONC comments and trailing commas outside strings. Preserve original in backup.
    pattern=r'"(?:\\.|[^"\\])*"|//[^\r\n]*|/\*[\s\S]*?\*/'
    plain=re.sub(pattern,lambda m:m[0] if m[0].startswith('"') else ' ',text)
    plain=re.sub(r'"(?:\\.|[^"\\])*"|,\s*(?=[}\]])',lambda m:m[0] if m[0][0]=='"' else '',plain)
    return json.loads(plain)


def profile(name,context):
    image=bool(gateway.vision_model(name))
    efforts=lai.efforts(name)
    return dict(name='Qwen4 35B OpenUncensored' if name=='qwen4-lora' else name,
                tool_call=True,reasoning=len(efforts)>1,attachment=image,
                modalities=dict(input=['text','image'] if image else ['text'],output=['text']),
                variants={level:dict(reasoningEffort='none' if level=='off' else level)
                          for level in efforts} if len(efforts)>1 else {},
                limit=dict(context=context,output=min(8192,context//4)))


def configure(folder,root,config,replace=False,dry_run=False):
    candidates=[folder/name for name in ('kilo.jsonc','kilo.json') if (folder/name).exists()]
    if len(candidates)>1:
        raise ValueError('Both kilo.jsonc and kilo.json exist. Consolidate the global configuration first.')
    path=candidates[0] if candidates else folder/'kilo.jsonc'
    original=path.read_text('utf-8-sig') if path.exists() else '{}'
    settings=load_config(original)
    key=root/'state/provider.key'
    model=config['default_model']
    if model not in gateway.models():
        raise ValueError('Install a default LAI model before configuring Kilo')
    context=min(config['context_pool'],config['max_context'])
    provider=dict(name='LAI',npm='@ai-sdk/openai-compatible',
                  options=dict(baseURL=f'http://127.0.0.1:{gateway.port()}/v1',
                               apiKey='{file:'+key.as_posix()+'}'),
                  models={n:profile(n,context) for n in gateway.models()})
    mcp=dict(type='local',command=[str(root/'.venv/Scripts/python.exe'),str(root/'lai.py'),'mcp'],
             enabled=True,timeout=90000)
    for section,value in [('provider',provider),('mcp',mcp)]:
        entries=settings.setdefault(section,{})
        if 'lai' in entries and entries['lai']!=value and not replace:
            raise ValueError('Existing LAI entry differs. Review it and use --replace for this checkout.')
        entries['lai']=value
    settings['model']='lai/'+model
    compaction=settings.setdefault('compaction',{})
    compaction.setdefault('threshold_percent',70)
    plugin=(root/'kilo-compaction.mjs').resolve().as_uri()
    plugins=settings.setdefault('plugin',[])
    if replace:
        plugins[:]=[p for p in plugins if not (isinstance(p,str) and p.startswith('file:') and p.endswith('/kilo-compaction.mjs'))]
    if plugin not in plugins:
        plugins.append(plugin)
    settings.setdefault('permission',dict(bash='ask',edit='ask',external_directory='ask'))
    print('Kilo configuration',path,'model',settings['model'],'endpoint',provider['options']['baseURL'])
    if dry_run:
        return
    folder.mkdir(parents=True,exist_ok=True)
    if not key.exists():
        with key.open('x',encoding='ascii') as f:
            f.write(secrets.token_urlsafe(36))
    if len(key.read_text('ascii').strip())<32:
        raise ValueError('Invalid existing provider key')
    if settings==load_config(original):
        print('Already configured')
        return
    if path.exists():
        backup=path.with_name(path.name+'.lai-'+uuid.uuid4().hex[:8]+'.bak')
        shutil.copy2(path,backup)
        print('Backup',backup)
    lai.write(path,settings)
    print('Reload VS Code after starting the updated LAI worker.')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--replace',action='store_true',help='Replace previous LAI entries after moving or changing limits')
    parser.add_argument('--dry-run',action='store_true')
    args=parser.parse_args()
    lai.refresh_settings()
    try:
        configure(Path.home()/'.config/kilo',lai.ROOT,lai.CFG,args.replace,args.dry_run)
    except (ValueError,OSError,TypeError) as exc:
        parser.error(str(exc))


if __name__=='__main__':
    main()
