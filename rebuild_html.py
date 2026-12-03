


from pathlib import Path
import argparse
import json
import os
import shutil
import tempfile
from datetime import datetime
from stt_plus import write_editor


def main():
    parser = argparse.ArgumentParser(description='Rebuild HTML transcripts without changing JSON or audio.')
    parser.add_argument('directory', nargs='?', type=Path, default=Path('transcripts'))
    args = parser.parse_args()
    root = args.directory.resolve()
    if not root.is_dir():
        parser.error(f'Folder not found: {root}')
    done = failed = 0
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    for source in sorted(root.rglob('transcript.json')):
        if '.cache' in source.relative_to(root).parts:
            continue
        target = source.with_name('transcript.html')
        temp = None
        try:
            data = json.loads(source.read_text(encoding='utf-8'))
            if not isinstance(data.get('turns'), list) or not data.get('source') or not data.get('sha256'):
                raise ValueError('Not a supported transcript JSON file')
            fd, name = tempfile.mkstemp(prefix='.html-rebuild-', suffix='.tmp', dir=source.parent)
            os.close(fd)
            temp = Path(name)


            write_editor(temp, data)
            if target.exists():
                shutil.copy2(target, target.with_name(f'transcript.before-{stamp}.html'))
            os.replace(temp, target)
            print(f'OK: {target}')
            done += 1
        except Exception as exc:
            print(f'FAILED: {source}: {exc}')
            failed += 1
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
    print(f'Updated: {done}; failed: {failed}. JSON and audio unchanged.')
    return int(failed > 0)


if __name__ == '__main__':
    raise SystemExit(main())
