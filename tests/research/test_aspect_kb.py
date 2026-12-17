import json
from pathlib import Path

from experiments.extraction_v2.fusion import aspect_index, taxonomy
from experiments.extraction_v2.validation import validate_aspect
from marketlens.knowledge.aspects import aspect_kb


def test_reviewed_aspect_catalog_and_compatible_views():
    active = aspect_kb.aspect_catalog('0.1.4')
    assert len(active) == len({row['aspect_id'] for row in active}) == 31
    for version, count in [('0.1.2', 18), ('0.1.3', 19)]:
        assert aspect_kb.aspect_catalog(version) == active[:count]
    resource = Path(aspect_kb.__file__).with_name('aspect_kb_v014.json')
    assert json.loads(resource.read_text(encoding='utf-8')) == active


def test_foundation_aspect_filter_and_reviewed_alias():
    rows = taxonomy('粉底液', kb_version='0.1.4')
    assert len(rows) == 22
    supplied = aspect_index(rows)
    mapped = validate_aspect({'kind': 'opinion', 'aspect': {'status': 'candidate', 'label': '色号匹配度'}}, supplied)
    assert (mapped['standard_aspect_id'], mapped['mapping_status']) == ('shade_match', 'reviewed_alias')
