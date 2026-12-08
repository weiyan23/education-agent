"""Load and snapshot static Java generation guidance."""
import json
import os
from pathlib import Path

from profiling.run_store import fingerprint


DEFAULT_SKILL_PROFILE = 'numeric-checked-v1'
SKILL_SELECTION_SCHEMA = 'generation-skill-selection-v1'
MAX_LIBRARY_BYTES = 1024 * 1024
_CONFIG_DIR = Path(__file__).resolve().parents[1] / 'config' / 'generation-skills'
_PROFILE_LABELS = {
    DEFAULT_SKILL_PROFILE: '数值核实反馈增补版（默认）',
    'hasp-text-v1': '样例性质提醒增补版（试用）',
    'modular-v0': '模块化父库',
    'assistant-v1': '助手版',
    'wiki-v1': '旧 WikiSkill 版',
    'none': '无技能',
}


def profile_options():
    return [{'value': name, 'label': label} for name, label in _PROFILE_LABELS.items()]


def _nonempty_text(value):
    return isinstance(value, str) and bool(value.strip())


def validate_library(library):
    if (not isinstance(library, dict) or set(library) != {'general', 'specialists'}
            or not _nonempty_text(library['general']) or not isinstance(library['specialists'], list)):
        raise ValueError('Skill library requires general text and a specialists list')
    ids = set()
    for row in library['specialists']:
        if (not isinstance(row, dict) or set(row) != {'id', 'targets', 'when', 'text'}
                or any(not _nonempty_text(row[key]) for key in ('id', 'when', 'text'))
                or not isinstance(row['targets'], list) or not row['targets']
                or any(not _nonempty_text(target) for target in row['targets'])):
            raise ValueError('Specialist requires id, targets, when and text')
        if row['id'] in ids or row['id'] == 'general':
            raise ValueError('Specialist IDs must be unique and may not be general')
        ids.add(row['id'])
    return library


def select_skills(library, target_concept_ids):
    validate_library(library)
    targets = set(target_concept_ids)
    specialists = library['specialists']
    selected = [row for row in specialists if targets.intersection(row['targets'])]
    text = library['general']
    if specialists:
        text += '\n\n' + '\n\n'.join(row['when'] + '\n' + row['text'] for row in selected)
    return {'selected_skill_ids': [row['id'] for row in selected], 'text': text}


def validate_library_output_size(library):
    """Match the UTF-8, indent and native text newlines of atomic_json."""
    contents = json.dumps(library, ensure_ascii=False, indent=2).replace('\n', os.linesep)
    if len(contents.encode('utf-8')) > MAX_LIBRARY_BYTES:
        raise ValueError('Candidate skill library would exceed the loadable file size')


def _read_json(path):
    try:
        with path.open('rb') as source:
            raw = source.read(MAX_LIBRARY_BYTES + 1)
        if len(raw) > MAX_LIBRARY_BYTES:
            raise ValueError(f'Skill library file is too large: {path}')
        return json.loads(raw.decode('utf-8-sig'))
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f'Cannot read skill library JSON: {path}') from exc


def _builtin_library_and_provenance(profile):
    return (_read_json(_CONFIG_DIR / f'{profile}.json'),
            _read_json(_CONFIG_DIR / 'manifest.json')[profile])


def load_skill_selection(target_concept_ids, *, profile=DEFAULT_SKILL_PROFILE, library_path=None):
    if library_path is not None:
        if profile not in (DEFAULT_SKILL_PROFILE, 'custom'):
            raise ValueError('Choose a built-in skill profile or a custom library file')
        path = Path(library_path)
        profile = 'custom'
        library = _read_json(path)
        provenance = {'source': str(path)}
    elif not isinstance(profile, str) or profile not in _PROFILE_LABELS:
        raise ValueError(f'Unknown skill profile: {profile!r}')
    elif profile == 'none':
        library = None
        provenance = {'source': None}
    else:
        library, provenance = _builtin_library_and_provenance(profile)
    selected = ({'selected_skill_ids': [], 'text': ''} if profile == 'none'
                else select_skills(library, target_concept_ids))
    return {
        'schema': SKILL_SELECTION_SCHEMA,
        'profile': profile,
        'library': library,
        'library_sha256': fingerprint(library),
        **selected,
        'provenance': provenance,
    }


def validate_skill_selection(selection, target_concept_ids):
    fields = {'schema', 'profile', 'library', 'library_sha256', 'selected_skill_ids', 'text', 'provenance'}
    if (not isinstance(selection, dict) or set(selection) != fields
            or selection['schema'] != SKILL_SELECTION_SCHEMA
            or not isinstance(selection['profile'], str) or not isinstance(selection['provenance'], dict)):
        raise ValueError('Invalid skill selection snapshot')
    profile = selection['profile']
    library = selection['library']
    provenance = selection['provenance']
    if profile == 'none':
        if library is not None or provenance != {'source': None}:
            raise ValueError('No-skill profile requires a null library and source')
        selected = {'selected_skill_ids': [], 'text': ''}
    elif profile == 'custom':
        if not _nonempty_text(provenance.get('source')):
            raise ValueError('Custom skill selection requires a source path')
        selected = select_skills(library, target_concept_ids)
    elif profile in _PROFILE_LABELS:
        builtin_library, builtin_provenance = _builtin_library_and_provenance(profile)
        if library != builtin_library or provenance != builtin_provenance:
            raise ValueError('Skill selection does not match the built-in profile and its source')
        selected = select_skills(library, target_concept_ids)
    else:
        raise ValueError(f'Unknown skill profile: {profile!r}')
    if (selection['library_sha256'] != fingerprint(library)
            or any(selection[key] != value for key, value in selected.items())):
        raise ValueError('Skill selection does not match its library and targets')
    return selection
