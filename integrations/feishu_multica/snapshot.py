"""Independent, bounded Base snapshots used to verify an agent's coverage.

Only official read commands are issued. The reader keeps the source view filter,
adds the exact requested version, and refuses partial or inconsistent exports.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
import stat
import tempfile
from urllib.parse import urlsplit


PAGE_LIMIT = 2000
MAX_ROWS = 100000
MAX_PAGE_BYTES = 10 * 1024 * 1024
_ID = re.compile(r'[A-Za-z0-9]{1,200}\Z')
_VERSION = re.compile(r'\d+\.\d+(?:\.\d+)?\Z')
_URL = re.compile(r'https://[^\s<>\[\]()\"\'`]+', re.I)
_ANY_LINK = re.compile(r'[A-Za-z][A-Za-z0-9+.-]*://[^\s<>\[\]()\"\'`]+')


def _identifier(value, prefix, label):
    if not isinstance(value, str) or not _ID.fullmatch(value) or not value.startswith(prefix):
        raise ValueError(f'snapshot: invalid {label}')
    return value


def _data(value, operation):
    if (not isinstance(value, dict) or value.get('ok') is not True
            or value.get('identity') != 'bot' or not isinstance(value.get('data'), dict)):
        raise ValueError(f'snapshot: {operation} returned no successful bot result')
    return value['data']


def _combined_filter(raw_filter, version):
    """Tuple filters support conjunction only here; never flatten an OR."""
    original = deepcopy(raw_filter)
    if raw_filter is None:
        original = {'logic': 'and', 'conditions': []}
    if (not isinstance(original, dict) or set(original) - {'logic', 'conditions'}
            or original.get('logic', 'and') != 'and' or not isinstance(original.get('conditions'), list)):
        raise ValueError('snapshot: unsupported view filter; cannot safely combine with version')
    original.setdefault('logic', 'and')
    for condition in original['conditions']:
        if (not isinstance(condition, list) or len(condition) not in (2, 3)
                or not isinstance(condition[0], str) or not condition[0]
                or not isinstance(condition[1], str) or not condition[1]):
            raise ValueError('snapshot: malformed view condition')
        if len(condition) == 2 and condition[1] not in {'empty', 'non_empty'}:
            raise ValueError('snapshot: missing view condition operand')
    combined = deepcopy(original)
    combined['conditions'].append(['所属版本', 'intersects', [version]])
    return original, combined


def _prd_urls(raw):
    urls = []
    for found in _URL.findall(raw):
        value = found.rstrip('.,;:!?，。；：！？、')
        try:
            parsed = urlsplit(value)
            valid = (parsed.hostname and parsed.username is None and parsed.password is None
                     and parsed.port in (None, 443))
        except ValueError:
            valid = False
        if not valid:
            continue
        # Preserve unsupported resource types too. The reviewer must report them,
        # not silently drop a second link next to a supported Feishu document.
        if value not in urls:
            urls.append(value)
    return urls


def _rows(path, manifest):
    if not path.exists() or path.is_symlink():
        raise ValueError('snapshot: records artifact missing or unsafe')
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_PAGE_BYTES:
        raise ValueError('snapshot: records artifact is not a bounded regular file')
    try:
        with path.open('rb') as stream:
            data = stream.read(MAX_PAGE_BYTES + 1)
        if len(data) > MAX_PAGE_BYTES:
            raise ValueError('oversized')
        rows = [json.loads(line) for line in data.splitlines() if line.strip()]
    except (ValueError, UnicodeDecodeError):
        raise ValueError('snapshot: invalid records artifact') from None
    count = manifest.get('records_count')
    if type(count) is not int or count < 0 or count > PAGE_LIMIT or len(rows) != count:
        raise ValueError('snapshot: record count disagrees with manifest')
    if 'record_file_size_bytes' in manifest and manifest['record_file_size_bytes'] != len(data):
        raise ValueError('snapshot: artifact size disagrees with manifest')
    return rows


def read_snapshot(config, version, work_dir: Path, execute):
    """Return a frozen version manifest; execute has CliClients._execute's shape."""
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise ValueError('snapshot: version must be an exact numeric version')
    command = config.get('reader_lark_command', config.get('lark_command', ['lark-cli']))
    if (not isinstance(command, list) or not command
            or any(not isinstance(x, str) or not x or '\0' in x for x in command)):
        raise ValueError('snapshot: reader command must be an argument list')
    profile = config.get('reader_profile', 'Puzzle-robot')
    if not isinstance(profile, str) or not profile or '\0' in profile:
        raise ValueError('snapshot: reader profile is invalid')
    expected = config.get('expected_reader_app_id', 'cli_aa672929cb781c01')
    base = _identifier(config.get('base_token'), '', 'base_token')
    table = _identifier(config.get('table_id'), 'tbl', 'table_id')
    view = _identifier(config.get('view_id'), 'vew', 'view_id')
    source = config.get('source_url')
    if not isinstance(source, str) or not source.startswith('https://'):
        raise ValueError('snapshot: source_url is required')
    root = Path(work_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='source-snapshot-', dir=root))
    prefix = [*command, '--profile', profile]
    identity = execute([*prefix, 'whoami', '--as', 'bot'], 'snapshot reader identity', cwd=folder)
    if (not isinstance(identity, dict) or identity.get('appId') != expected
            or identity.get('identity') != 'bot' or identity.get('available') is not True):
        raise ValueError('snapshot: wrong or unavailable reader bot')
    target = ['--base-token', base, '--table-id', table]
    fields = _data(execute([*prefix, 'base', '+field-list', *target, '--as', 'bot'],
                           'snapshot fields', cwd=folder), 'fields').get('fields')
    if not isinstance(fields, list):
        raise ValueError('snapshot: field schema missing')
    names = {}
    for field in fields:
        if isinstance(field, dict) and field.get('name') in {'文本', '所属版本', 'PRD'}:
            name = field['name']
            if name in names:
                raise ValueError('snapshot: required field names are ambiguous')
            names[name] = field
    if (set(names) != {'文本', '所属版本', 'PRD'}
            or names['文本'].get('type') != 'text' or names['PRD'].get('type') != 'text'
            or names['所属版本'].get('type') != 'select' or names['所属版本'].get('multiple') is not False):
        raise ValueError('snapshot: required field schema changed')
    view_data = _data(execute([*prefix, 'base', '+view-get-filter', *target,
                               '--view-id', view, '--as', 'bot'],
                              'snapshot view filter', cwd=folder), 'view filter')
    if 'filter' not in view_data:
        raise ValueError('snapshot: view filter was not returned')
    original, combined = _combined_filter(view_data['filter'], version)
    offset, revision = 0, None
    records, seen, pages = [], set(), []
    while True:
        output = f'page-{len(pages):04d}.ndjson'
        argv = [*prefix, 'base', '+record-list', *target, '--view-id', view,
                '--filter-json', json.dumps(combined, ensure_ascii=False, separators=(',', ':')),
                '--field-id', '文本', '--field-id', '所属版本', '--field-id', 'PRD',
                '--format', 'ndjson', '--output', output, '--limit', str(PAGE_LIMIT),
                '--offset', str(offset), '--as', 'bot']
        manifest = execute(argv, 'snapshot records', cwd=folder)
        if (not isinstance(manifest, dict) or manifest.get('base_token') != base
                or manifest.get('table_id') != table or manifest.get('format') != 'ndjson'
                or type(manifest.get('has_more')) is not bool):
            raise ValueError('snapshot: invalid record manifest or wrong source')
        rev = manifest.get('rev')
        if type(rev) is not int or rev < 0:
            raise ValueError('snapshot: missing source revision')
        if revision is not None and revision != rev:
            raise ValueError('snapshot: source revision changed during pagination')
        revision = rev
        rows = _rows(folder / output, manifest)
        if len(records) + len(rows) > MAX_ROWS:
            raise ValueError('snapshot: row limit exceeded; full scope not captured')
        for row in rows:
            if not isinstance(row, dict) or not {'record_id', '文本', '所属版本', 'PRD'} <= row.keys():
                raise ValueError('snapshot: invalid record object')
            record_id = _identifier(row.get('record_id'), 'rec', 'record_id')
            if record_id in seen:
                raise ValueError('snapshot: duplicate record across pages')
            versions = row.get('所属版本')
            if versions != [version]:
                raise ValueError('snapshot: returned record does not match exact requested version')
            title, raw = row.get('文本'), row.get('PRD')
            if title is not None and not isinstance(title, str):
                raise ValueError('snapshot: unexpected title cell type')
            if raw is not None and not isinstance(raw, str):
                raise ValueError('snapshot: unexpected PRD cell type')
            urls = _prd_urls(raw or '')
            references = _ANY_LINK.findall(raw or '') + re.findall(r'\]\(([^)]+)\)', raw or '')
            unsupported = list(dict.fromkeys(reference.rstrip('.,;:!?，。；：！？、')
                               for reference in references
                               if reference.rstrip('.,;:!?，。；：！？、') not in urls))
            unparsed = bool(unsupported or (raw and raw.strip() and not urls))
            limitation = f'{record_id}: PRD 单元格含未解析或不支持的链接/内容，未完整读取。' if unparsed else None
            records.append({'record_id': record_id, 'title': title or '', 'prd_urls': urls,
                            'raw_prd': raw, 'versions': versions,
                            'raw_record': deepcopy(row),
                            'unparsed_prd': unparsed, 'unparsed_references': unsupported,
                            'source_limitation': limitation})
            seen.add(record_id)
        pages.append({'offset': offset, 'records_count': len(rows), 'has_more': manifest['has_more'],
                      'next_offset': manifest.get('next_offset'), 'rev': rev,
                      'artifact': str(folder / output)})
        if not manifest['has_more']:
            break
        next_offset = manifest.get('next_offset')
        if not rows or type(next_offset) is not int or next_offset != offset + len(rows):
            raise ValueError('snapshot: pagination gap or non-advancing offset')
        if len(records) >= MAX_ROWS:
            raise ValueError('snapshot: row limit reached with more pages outstanding')
        offset = next_offset
    return {'schema_version': 1, 'version': version, 'table_complete': True,
            'query': {'source_url': source, 'table_id': table, 'view_id': view,
                      'view_filter': original, 'combined_filter': combined},
            'requirements': records, 'pages': pages, 'rev': revision,
            'limitations':[r['source_limitation'] for r in records if r['source_limitation']]}


def verify_snapshot(result, snapshot):
    """Require an exact requirement/PRD mapping against independently read data."""
    if not isinstance(result, dict) or not isinstance(snapshot, dict):
        raise ValueError('snapshot: result and snapshot must be objects')
    if snapshot.get('table_complete') is not True or result.get('table_complete') is not True:
        raise ValueError('snapshot: complete source and review scope are both required')
    if result.get('version') != snapshot.get('version'):
        raise ValueError('snapshot: version differs from frozen source')
    for key in ('source_url', 'table_id', 'view_id'):
        if result.get('query', {}).get(key) != snapshot.get('query', {}).get(key):
            raise ValueError('snapshot: review source differs from frozen source')
    expected, actual = {}, {}
    for rows, mapping in ((snapshot.get('requirements'), expected), (result.get('requirements'), actual)):
        if not isinstance(rows, list):
            raise ValueError('snapshot: requirements list missing')
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError('snapshot: invalid requirement')
            identity = row.get('record_id')
            urls = row.get('prd_urls')
            if (not isinstance(identity, str) or identity in mapping or not isinstance(urls, list)
                    or any(not isinstance(url, str) for url in urls) or len(urls) != len(set(urls))):
                raise ValueError('snapshot: invalid or repeated requirement mapping')
            mapping[identity] = (row.get('title'), set(urls))
    if actual != expected:
        raise ValueError('snapshot: review dropped, added or changed a source requirement/PRD link')
    results = {row['record_id']:row for row in result['requirements']}
    for row in snapshot['requirements']:
        if row.get('unparsed_prd'):
            if results[row['record_id']].get('status') == 'read':
                raise ValueError('snapshot: unparsed PRD content cannot count as fully read')
            if row['source_limitation'] not in result.get('limitations',[]):
                raise ValueError('snapshot: unparsed PRD source limitation was lost')
    return result
