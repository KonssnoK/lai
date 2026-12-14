"""Optional offline MiniLM embeddings. Only explicit setup downloads weights."""
from functools import lru_cache
from collections import OrderedDict
import hashlib
from threading import Lock
from engine import ROOT

MODEL=ROOT/'models'/'all-MiniLM-L6-v2'
REV='1110a243fdf4706b3f48f1d95db1a4f5529b4d41'
FILES={'onnx/model_quint8_avx2.onnx':'b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21',
       'tokenizer.json':'cb202bfe2e3c98645018a6d12f182a434c9d3e02'}
lock=Lock()
vectors_by_digest=OrderedDict()


def install():
    import httpx
    MODEL.mkdir(parents=True,exist_ok=True)
    for name,digest in FILES.items():
        url=f'https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/{REV}/{name}'
        data=httpx.get(url,follow_redirects=True,timeout=90).raise_for_status().content
        actual=hashlib.sha256(data) if len(digest)==64 else hashlib.sha1(f'blob {len(data)}\0'.encode()+data)
        if actual.hexdigest()!=digest:
            raise ValueError('Model checksum mismatch')
        (MODEL/name.split('/')[-1]).write_bytes(data)


@lru_cache(maxsize=1)
def encoder():
    import onnxruntime as ort
    from tokenizers import Tokenizer
    tokenizer=Tokenizer.from_file(str(MODEL/'tokenizer.json'))
    tokenizer.enable_truncation(max_length=256)
    tokenizer.enable_padding()
    opts=ort.SessionOptions()
    opts.intra_op_num_threads=2
    session=ort.InferenceSession(str(MODEL/'model_quint8_avx2.onnx'),opts,providers=['CPUExecutionProvider'])
    return tokenizer,session


def similarity(query,docs):
    if not (MODEL/'model_quint8_avx2.onnx').exists():
        return None
    try:
        import numpy as np
        with lock:
            tokenizer,session=encoder()
            texts=[query,*docs]
            keys=[hashlib.sha256(text.encode()).digest() for text in texts]
            vectors={}
            missing={}
            for key,text in zip(keys,texts,strict=True):
                if key in vectors_by_digest:
                    vectors[key]=vectors_by_digest[key]
                    vectors_by_digest.move_to_end(key)
                else:
                    missing[key]=text
            pending=list(missing)
            for i in range(0,len(pending),16):
                ids=pending[i:i+16]
                batch=tokenizer.encode_batch([missing[k] for k in ids])
                mask=np.array([b.attention_mask for b in batch],dtype=np.int64)
                inputs=dict(input_ids=np.array([b.ids for b in batch],dtype=np.int64),
                            attention_mask=mask,token_type_ids=np.zeros_like(mask))
                out=session.run(None,inputs)[0]
                pooled=(out*mask[:,:,None]).sum(axis=1)
                normalized=pooled/np.maximum(np.linalg.norm(pooled,axis=1,keepdims=True),1e-8)
                for key,vector in zip(ids,normalized,strict=True):
                    vectors[key]=vectors_by_digest[key]=vector.copy()
                    if len(vectors_by_digest)>1024:
                        vectors_by_digest.popitem(last=False)
            return np.array([vectors[k] for k in keys[1:]])@vectors[keys[0]]
    except Exception:
        return None  # The caller labels keyword-only results explicitly.


if __name__=='__main__':
    install()
    if similarity('automobile',['car']) is None:
        raise RuntimeError('Install requirements-memory.txt to enable embeddings')
    print('Local MiniLM ready')
