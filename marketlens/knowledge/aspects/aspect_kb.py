"""Pilot taxonomy shared across categories. No writes to product identity knowledge."""
import json
from pathlib import Path
from functools import lru_cache

VERSION = '0.1'
REVIEWED_VERSION = '0.1.4'
MVP_ASPECT_VERSIONS = ('0.1.2', '0.1.3', REVIEWED_VERSION)
ASPECT_REVIEW_MIN_PENDING = 21
ASPECT_REVIEW_MIN_SOURCES = 5
# Each row represents a reusable distinction. Conditions stay in the Claim.
SEED = [
    ('price', '价格', '支付金额及贵贱评价', ['售价', '贵不贵'], ['*'], '购买', '有点贵', '值不值得买'),
    ('value', '性价比', '在价格约束下的价值或体验', ['值不值', '性价比'], ['*'], '购买', '这个价位很值', '只说售价'),
    ('packaging', '包装易用性', '包装在操作和取用方面的便利性', ['好挤', '泵头'], ['*'], '使用', '按压取用方便', '只评价图案或漏液'),
    ('scent', '香味', '香气的气味、浓淡及偏好', ['气味', '味道', '香型'], ['护手霜', '粉底液', '腮红'], '感官', '淡淡的花香', '香味过半小时消失'),
    ('scent_duration', '留香时长', '涂抹后香气实际持续多久', ['留香', '持香'], ['护手霜'], '感官', '能留香两小时', '香气闻着浓'),
    ('moisturizing', '保湿滋润', '减少手部干燥或补充滋润的体感及效果', ['滋润度', '保湿效果', '保湿能力'], ['护手霜'], '功效', '干手用着很滋润', '只说质地油或厚'),
    ('absorption', '吸收表现', '涂抹后被皮肤吸收的速度或程度', ['吸收性', '吸收速度'], ['护手霜'], '使用', '抹完很快吸收', '涂后黏，不明确是否吸收'),
    ('texture', '产品质地', '产品本身稀稠、厚薄、油膏或乳液状等特征', ['质地', '膏体'], ['护手霜','粉底液','腮红'], '感官', '很轻薄的乳液质地', '只评价干后黏手'),
    ('residue', '涂后残留感', '吸收前后可感的粘腻、浮油、油膜或无残留', ['黏腻感', '油膜感', '涂后肤感'], ['护手霜'], '感官', '用完不黏手', '膏体浓稠'),
    ('coverage', '遮瑕能力', '遮盖斑点、痘印等瑕疵的程度', ['遮瑕力'], ['粉底液'], '妆效', '痘印能遮住', '颜色暗沉'),
    ('makeup_wear', '持妆能力', '上妆后一段时间维持妆面状态的能力', ['持妆力', '持妆表现'], ['粉底液','腮红'], '妆效', '下午还没脱妆', '刚上脸不均匀'),
    ('pigmentation', '显色度', '上色强度或多次叠涂才能显色的程度', ['饱和度', '显色'], ['腮红'], '妆效', '轻扫一下就很显色', '偏橘或偏冷'),
    ('audio_quality', '整体音质', '没有细分音频维度时的总体声音质量判断', ['音质', '音质表现'], ['耳机'], '声音', '声音整体很棒', '只说低频或音场'),
    ('noise_reduction', '降噪能力', '耳机降低佩戴者听见的环境噪声的能力', ['降噪效果', '降噪性能'], ['耳机'], '声音', '地铁噪音明显减弱', '通话麦克风滤除背景噪音'),
    ('wear_comfort', '佩戴舒适度', '耳朵和头部在佩戴过程中的身体舒适感', ['耳部舒适度', '夹耳', '压头'], ['耳机'], '佩戴', '戴久不压耳朵', '运动时容易掉'),
    ('wear_stability', '佩戴稳定性', '耳机在运动或改变姿态时保持佩戴位置的能力', ['不易掉', '佩戴牢固'], ['耳机'], '佩戴', '跑步不掉', '戴久耳朵疼'),
]
KEYS = ('aspect_id', 'canonical_name', 'definition', 'aliases',
        'applicable_categories', 'dimension', 'inclusion_examples', 'exclusion_examples')
ASPECTS = [dict(zip(KEYS, (*row[:-2], [row[-2]], [row[-1]])),
                version=VERSION, status='pilot') for row in SEED]


@lru_cache(maxsize=3)
def aspect_catalog(version):
    if version == VERSION:
        return ASPECTS
    additions = {'0.1.3': ('0.1.2', 'aspect_kb_v013_reviewed.json'),
                 '0.1.4': ('0.1.3', 'aspect_kb_v014_reviewed.json')}
    if version in additions:
        parent, filename = additions[version]
        reviewed = Path(__file__).with_name(filename)
        return [*aspect_catalog(parent), *json.loads(reviewed.read_text(encoding='utf8'))]
    files = {'0.1.1':'aspect_kb_v011.json', '0.1.2':'aspect_kb_v012.json'}
    if version not in files:
        raise ValueError('unsupported_aspect_kb_version')
    return json.loads(Path(__file__).with_name(files[version]).read_text(encoding='utf8'))


def aspect_snapshot(version, path):
    rows = json.loads(Path(path).read_bytes())
    if (not isinstance(rows, list) or not rows or not all(isinstance(row, dict) and
            isinstance(row.get('aspect_id'), str) and isinstance(row.get('applicable_categories'), list) and
            isinstance(row.get('version'), str) and 'status' in row for row in rows)):
        raise ValueError('invalid_aspect_kb_snapshot')
    if len({row['aspect_id'] for row in rows})!=len(rows) or not any(row['version']==version for row in rows):
        raise ValueError('invalid_aspect_kb_snapshot_version')
    return rows


def retrieve(category, arm, *, version=VERSION):
    if arm not in {'B', 'C', 'cold'}:
        raise ValueError('unsupported_experiment_arm')
    if arm == 'B':
        return []
    rows = aspect_catalog(version)
    return [row for row in rows if '*' in row['applicable_categories']
            or (arm == 'C' and category in row['applicable_categories'])]
