"""Shared extraction profile and explicit credential access."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
from .schema import VERSION

ROOT = Path(__file__).resolve().parent

def prompt_config(model='qwen-flash'):
    raw = (ROOT / (VERSION + '.txt')).read_bytes()
    manifest = json.loads((ROOT / 'prompt_manifest.json').read_text(encoding='utf-8'))
    sha = hashlib.sha256(raw).hexdigest()
    if sha != manifest['sha256']: raise ValueError('prompt_digest_changed')
    return dict(prompt_version=VERSION, prompt_sha256=sha, prompt=raw.decode('utf-8'),
        model=model, params=dict(response_format=dict(type='json_object'), max_tokens=16384),
        provider='marketlens.annotation.ai.provider._request', sdk_available=importlib.util.find_spec('openai') is not None)


def api_key(env_file=None):
    """Read one named credential; never execute .env or persist its contents."""
    key = os.environ.get('DASHSCOPE_API_KEY')
    if not key and env_file:
        for line in Path(env_file).read_text(encoding='utf-8-sig').splitlines():
            line = line.strip()
            if line.startswith('export '): line = line[7:].strip()
            name, sep, value = line.partition('=')
            if sep and name.strip() == 'DASHSCOPE_API_KEY':
                value = value.strip()
                if value[:1] in ('"', "'"):
                    end = value.find(value[0], 1)
                    if end < 0: raise ValueError('credential_file_quoting_invalid')
                    key = value[1:end]
                else: key = value.split(' #', 1)[0].strip()
    if not key: raise ValueError('DASHSCOPE_API_KEY_required')
    return key.strip()
