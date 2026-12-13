"""Convert the pinned Qwen4 35B rank-two PEFT adapter for llama.cpp."""
import json
import re
import struct
import tempfile
from pathlib import Path

NAME='Qwen4-35B-A3B-Uncensored-LoRA'
REVISION='9ee1c4d4a1857b24a48693361224671d3b54e30c'
HASHES={
    'adapter_config.json':'033f49d945456075c94afe5ab5b9464d36ce2af1bc5779304cd8869434bf27ea',
    'adapter_model.safetensors':'06d3def6a8db4cb0024aa90af66f18c88dd719d203d9471ec7ea7a27cf035156',
}
TARGETS={'linear_attn.out_proj':'ssm_out','self_attn.o_proj':'attn_output',
         'mlp.shared_expert.down_proj':'ffn_down_shexp','mlp.experts':'ffn_down_exps'}


def string(s):
    data=s.encode()
    return struct.pack('<Q',len(data))+data


def expert_b(data):
    # PEFT ParamWrapper stores B[out,rank,expert]. GGUF needs B[expert,out,rank].
    src=memoryview(data).cast('I')
    dst=bytearray(len(data))
    words=memoryview(dst).cast('I')
    for expert in range(256):
        words[expert*4096:(expert+1)*4096]=src[expert::256]
    return dst


def convert(source,out):
    header=json.loads(source.read(int.from_bytes(source.read(8),'little')))
    start=source.tell()
    header.pop('__metadata__',None)
    if len(header)!=156:
        raise ValueError('Unexpected adapter tensor count')
    out.write(struct.pack('<4sIQQ',b'GGUF',3,len(header),4))
    for key,value in [('general.architecture','qwen4exp'),('general.type','adapter'),('adapter.type','lora')]:
        out.write(string(key)+struct.pack('<I',8)+string(value))
    out.write(string('adapter.lora.alpha')+struct.pack('<If',6,2.0))
    offset=0
    blocks=[]
    for key,entry in header.items():
        match=re.fullmatch(r'base_model\.model\.model\.language_model\.layers\.(\d+)\.(.+)\.lora_([AB])\.weight',key)
        if not match or entry['dtype']!='F32':
            raise ValueError('Unexpected adapter layout')
        target=TARGETS[match[2]]
        side=match[3].lower()
        name=f'blk.{match[1]}.{target}.weight.lora_{side}'
        experts=target=='ffn_down_exps'
        width=512 if target.startswith('ffn') else 4096
        dims=[width,2] if side=='a' else [2,2048]
        if experts:
            dims.append(256)
        first,last=entry['data_offsets']
        size=last-first
        if size!=4*dims[0]*dims[1]*(256 if experts else 1) or size%32:
            raise ValueError('Invalid tensor size')
        out.write(string(name)+struct.pack('<I',len(dims)))
        for d in dims:
            out.write(struct.pack('<Q',d))
        out.write(struct.pack('<IQ',0,offset))  # GGML_TYPE_F32
        blocks.append((first,size,experts and side=='b'))
        offset+=size
    out.write(bytes(-out.tell()%32))
    for first,size,transpose in blocks:
        source.seek(start+first)
        data=source.read(size)
        if len(data)!=size:
            raise ValueError('Truncated tensor')
        out.write(expert_b(data) if transpose else data)


def install(root,download):
    directory=root/'models'/NAME
    for filename,digest in HASHES.items():
        download(f'https://huggingface.co/OpenUncensored/{NAME}/resolve/{REVISION}/{filename}',
                 directory/filename,digest)
    dest=directory/'adapter.gguf'
    # On Windows a private temporary directory would leave owner-only permissions
    # on the renamed file. Inherit the model directory's permissions instead.
    tmp=tempfile.NamedTemporaryFile(dir=directory,suffix='.part',delete=False)
    path=Path(tmp.name)
    try:
        with tmp,(directory/'adapter_model.safetensors').open('rb') as src:
            convert(src,tmp)
        path.replace(dest)
    finally:
        path.unlink(missing_ok=True)
    print('Converted',dest,flush=True)
