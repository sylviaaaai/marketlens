"""Build the reviewed MarketLens source ZIP from committed files only."""
import argparse
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def build(repo, manifest_path, commit, destination):
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if manifest['format'] != 'marketlens-source-allowlist-v1':
        raise ValueError('unsupported release allowlist')
    cwd = repo.resolve(strict=True).as_posix()

    def git(*args):
        return subprocess.check_output(['git', '-c', f'safe.directory={cwd}', '-C', cwd, *args],
                                       env=dict(os.environ, GIT_OPTIONAL_LOCKS='0'))

    revision = git('rev-parse', '--verify', '--end-of-options', commit + '^{commit}').decode().strip()
    files = manifest['files']
    allowed_tools = set(manifest['omitted_engineering_files'])
    raw = git('archive', '--format=zip', revision)
    packed = BytesIO()
    with ZipFile(BytesIO(raw)) as source, ZipFile(packed, 'w') as release:
        names = [entry for entry in source.namelist() if not entry.endswith('/')]
        missing = sorted(files.keys() - set(names))
        extra = sorted(set(names) - files.keys() - allowed_tools)
        if missing or extra or len(names) != len(set(names)) or files.keys() & allowed_tools:
            raise ValueError(f'invalid release scope: missing={missing}; unexpected={extra}')
        for entry in sorted(files):
            if PurePosixPath(entry).is_absolute() or '..' in PurePosixPath(entry).parts or '\\' in entry or ':' in entry:
                raise ValueError(f'invalid release entry: {entry}')
            content = source.read(entry)
            if hashlib.sha256(content).hexdigest() != files[entry]:
                raise ValueError(f'release file digest mismatch: {entry}')
            member = ZipInfo('MarketLens-MVP/' + entry)
            release.writestr(member, content, compress_type=ZIP_DEFLATED, compresslevel=9)
    with destination.open('xb') as output:
        output.write(packed.getbuffer())
    return {'commit': revision, 'files': len(files), 'zip_sha256': hashlib.sha256(packed.getbuffer()).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', required=True, type=Path)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.repo, args.manifest, args.commit, args.out), indent=2))


if __name__ == '__main__':
    main()
