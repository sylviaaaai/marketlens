"""Versioned AI configs, bound source identity, and offline parameter policy.

No model SDK, credentials, Human answers, or network client belongs here.
"""
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re

from .. import search_labels as labels
from . import storage

PARAMETER_SOURCE = 'https://www.alibabacloud.com/help/en/model-studio/qwen-api-via-openai-chat-completions'
# Conservative allow-list, not a live capability or availability guarantee.
# Qwen2.5 model card: https://huggingface.co/Qwen/Qwen2.5-7B-Instruct
KNOWN_MODEL = 'qwen2.5-7b-instruct'
PROFILE = 'qwen2.5-7b-conservative-20261028'


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def capabilities(model_id):
    return dict(profile=PROFILE if model_id == KNOWN_MODEL else 'unverified',
                temperature=model_id == KNOWN_MODEL, max_tokens=8192 if model_id == KNOWN_MODEL else None)


def contract():
    """Immutable snapshot of the existing contract; not a new label schema."""
    return dict(schema_version=labels.SCHEMA,
        title=dict(title_category=list(labels.CATEGORIES), title_information_insufficient='boolean'),
        body=dict(body_content_state=list(labels.BODY_STATES),body_relevance_score=[0,1,2,None],
                  body_brand_count=[*labels.BRANDS,None],body_has_product_evaluation=[True,False,None],
                  body_promotion_signal=list(labels.PROMOTION)),
        comments_section=dict(comments_content_state=list(labels.COMMENT_STATES),
                              comments_relevance_score=[0,1,2,None], selected_comment_refs='sorted unique frozen observation_id integers'),
        assessment_status=['assessed','not_assessable'],reason_code=[None,'missing_text','blank_text','unable_to_assess'],
        note='string or null; required for image-dependent numeric scores and readable-source missing/unreadable claims',
        rules=['N/A is JSON null, never zero. Preserve existing assessment/source rules.',
               'Body score 2 requires brand count and product evaluation; otherwise both are null.',
               'Comments score 2 requires readable frozen evidence belonging to this Post; otherwise references are empty.',
               'Title/body/comments_section are exactly three items. Task instructions cannot change this contract.',
               'Future predictions must pass existing storage.valid_labels and service.validate_assessment.'],
        validator_sha256=digest(Path(labels.__file__).read_text(encoding='utf-8')))


def project_context(human_service, project):
    """Reuse public identity verification; never read Human annotation records."""
    identity = human_service.dataset_identity(project['project_id'])
    source, data, manifests, research, dataset, name, version, run, frozen, manifest_hash = identity
    return dict(annotation_database=str(human_service.path),annotation_project_id=project['project_id'],
                project_name=project['project_name'],source_database=source,source_data_dir=data,manifest_dir=manifests,
                research_project_id=research,dataset_id=dataset,dataset_name=name,dataset_version=version,
                source_run_id=run,frozen_at=frozen,manifest_sha256=manifest_hash,status='frozen')


def _require(ok, code):
    if not ok:
        raise ValueError(code)


def _context(context):
    keys={'annotation_database','annotation_project_id','project_name','source_database','source_data_dir','manifest_dir',
          'research_project_id','dataset_id','dataset_name','dataset_version','source_run_id','frozen_at','manifest_sha256','status'}
    _require(type(context) is dict and set(context)==keys, 'ai_context_invalid')
    _require(all(type(context[k]) is int and context[k]>0 for k in ('annotation_project_id','research_project_id','dataset_id','source_run_id')), 'ai_context_invalid')
    _require(all(isinstance(context[k],str) and context[k].strip() for k in keys-{'annotation_project_id','research_project_id','dataset_id','source_run_id'}), 'ai_context_invalid')
    _require(context['status']=='frozen' and re.fullmatch('[0-9a-f]{64}',context['manifest_sha256']), 'ai_context_invalid')
    return canonical(context)


def validate_config(provider, model_id, prompt, params, mode='zero_shot'):
    _require(provider=='qwen' and mode=='zero_shot', 'ai_provider_or_mode_invalid')
    _require(isinstance(model_id,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,199}',model_id), 'ai_model_invalid')
    _require(isinstance(prompt,str) and 0<len(prompt.strip())<=100000, 'ai_prompt_required')
    _require(not re.search(r'(?:sk-[A-Za-z0-9_-]{12,}|-----BEGIN .*PRIVATE KEY-----)',prompt+' '+model_id), 'ai_credential_in_config')
    _require(type(params) is dict and set(params)<= {'temperature','max_tokens'}, 'ai_params_invalid')
    caps=capabilities(model_id)
    _require(not params or caps['profile']!='unverified', 'ai_capability_unverified')
    if 'temperature' in params:
        t=params['temperature']
        _require(type(t) in (int,float) and math.isfinite(t) and 0<=t<2, 'ai_temperature_invalid')
    if 'max_tokens' in params:
        _require(type(params['max_tokens']) is int and 1<=params['max_tokens']<=caps['max_tokens'], 'ai_max_tokens_invalid')
    return caps


class AIConfigService:
    def __init__(self, path):
        self.path=Path(path).resolve()
        if self.path.exists():
            storage.validate_structure(self.path)

    def list_versions(self, context, config_key='default'):
        context_hash=digest(_context(context))
        if not self.path.exists():
            return []
        with storage.transaction(self.path) as c:
            return [dict(r) for r in c.execute('SELECT config_version_id,config_key,version_no,model_id,created_at,parent_config_version_id FROM ai_config_versions WHERE context_sha256=? AND config_key=? ORDER BY version_no', (context_hash,config_key))]

    def get(self, ident, context):
        with storage.transaction(self.path) as c:
            row=c.execute('SELECT * FROM ai_config_versions WHERE config_version_id=? AND context_sha256=?', (ident,digest(_context(context)))).fetchone()
            _require(row is not None,'ai_config_not_found')
            value=dict(row)
        _require(value['context_sha256']==digest(value['context_json']) and value['prompt_sha256']==digest(value['prompt']), 'ai_config_hash_invalid')
        _require(value['content_sha256']==digest(canonical({k:value[k] for k in self.CONTENT_FIELDS})), 'ai_config_hash_invalid')
        return value

    CONTENT_FIELDS=('context_json','config_key','provider','model_id','prompt','prompt_sha256','mode',
                    'inference_params_json','capability_profile','annotation_schema_version','contract_json')

    def save(self, context, *, provider, model_id, prompt, inference_params, save_request_id,
             parent_config_version_id=None, config_key='default', mode='zero_shot'):
        caps=validate_config(provider,model_id,prompt,inference_params,mode)
        _require(isinstance(config_key,str) and re.fullmatch(r'[A-Za-z0-9_-]{1,100}',config_key), 'ai_config_key_invalid')
        _require(not re.search(r'sk-[A-Za-z0-9_-]{12,}',config_key), 'ai_credential_in_config')
        _require(isinstance(save_request_id,str) and re.fullmatch(r'[A-Za-z0-9_-]{16,100}',save_request_id), 'ai_request_invalid')
        _require(parent_config_version_id is None or type(parent_config_version_id) is int and parent_config_version_id>0,'ai_parent_invalid')
        raw=_context(context);context_hash=digest(raw)
        content=dict(context_json=raw,config_key=config_key,provider=provider,model_id=model_id,prompt=prompt,
            prompt_sha256=digest(prompt),mode=mode,inference_params_json=canonical(inference_params),
            capability_profile=caps['profile'],annotation_schema_version=labels.SCHEMA,contract_json=canonical(contract()))
        content_hash=digest(canonical(content))
        storage.initialize(self.path)
        with storage.transaction(self.path,True) as c:
            existing=c.execute('SELECT * FROM ai_config_versions WHERE save_request_id=?',(save_request_id,)).fetchone()
            if existing:
                _require(existing['content_sha256']==content_hash and (parent_config_version_id is None or existing['parent_config_version_id']==parent_config_version_id), 'ai_request_conflict')
                return dict(existing)
            last=c.execute('SELECT config_version_id,version_no FROM ai_config_versions WHERE context_sha256=? AND config_key=? ORDER BY version_no DESC LIMIT 1',(context_hash,config_key)).fetchone()
            parent=parent_config_version_id if parent_config_version_id is not None else (last['config_version_id'] if last else None)
            if parent is not None:
                _require(c.execute('SELECT 1 FROM ai_config_versions WHERE config_version_id=? AND context_sha256=? AND config_key=?',(parent,context_hash,config_key)).fetchone() is not None,'ai_parent_invalid')
            values=dict(content,context_sha256=context_hash,version_no=last['version_no']+1 if last else 1,
                        parent_config_version_id=parent,content_sha256=content_hash,save_request_id=save_request_id,
                        created_at=datetime.now(timezone.utc).isoformat(timespec='milliseconds'))
            ident=c.execute('INSERT INTO ai_config_versions('+','.join(values)+') VALUES('+','.join('?' for _ in values)+')',tuple(values.values())).lastrowid
        return self.get(ident,context)
