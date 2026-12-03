import importlib
import sys
from pathlib import Path

FORMATS = 'md,html,txt,srt,json,docx,xlsx'
BATCH = {'file': 'accurate', 'fast': 'fast', 'meeting': 'meeting', 'conference': 'conference'}
SOURCES = ('system', 'mic', 'both')
HELP = '''Sovereign Transcription Toolkit 7.0.1

  stt                         Open GUI
  stt gui                     Open Qt GUI
  stt ui                      Install Qt GUI dependency (Windows launcher)
  stt legacy                  Open classic GUI
  stt file [path]             Accurate transcription (default: input)
  stt fast [path]             Fast transcription
  stt meeting [path]          Transcription with speaker diarization
  stt conference [path]       Diarization and chapters
  stt live [system|mic|both]   Live draft and final diarized transcript
  stt draft [system|mic|both]  Live draft only (default: system)
  stt recover SESSION         Recover a stopped LIVE session
  stt vocab                   Edit vocabulary
  stt apply [path]             Apply vocabulary to existing transcripts
  stt rebuild [path]           Rebuild HTML from JSON
  stt doctor                  Check environment
  stt devices                 List audio devices
  stt audit                   Read-only disk audit
  stt setup [-FreshCUDA]       Check or create environment (Windows launcher)
  stt version                 Show version
  stt raw [options]           Original command line without shortcut defaults
  stt raw --help              All original options

Live: --seconds 60, --lang uk, --live-model small, --no-final.
Batch: --lang uk, --model large-v3, --no-diarize, --format json.
Shortcuts use automatic device and language selection, resume, progress,
seven export formats and vocabulary.json if present. Use --no-vocabulary
on batch/live/recover shortcuts to disable automatic vocabulary.
Stop LIVE with Ctrl+C. Quote paths containing spaces.'''


def expand(argv, vocab_path=Path('vocabulary.json')):
    if not argv:
        return 'stt_plus', ['--gui']
    cmd, *args = argv
    if cmd in ('help', '-h', '--help'):
        return None, []
    if cmd == 'legacy':
        return 'gui', args
    if cmd == 'raw':
        return 'stt_plus', args
    if cmd in ('gui', 'doctor', 'devices', 'version'):
        return 'stt_plus', [{'gui': '--gui', 'doctor': '--doctor', 'devices': '--list-devices', 'version': '--version'}[cmd], *args]
    if cmd in ('vocab', 'apply', 'search'):
        return 'stt_terms', [{'vocab': 'edit', 'apply': 'apply', 'search': 'search'}[cmd], *args]
    if cmd == 'rebuild':
        return 'rebuild_html', args
    if cmd == 'audit':
        return 'stt_audit', args if args else ['--audit-only']
    if cmd not in (*BATCH, 'live', 'draft', 'recover'):
        raise ValueError(f'Unknown command: {cmd}. Run stt help or stt raw --help.')
    if any(x in ('-h', '--help') for x in args):
        return 'stt_plus', ['--help']
    disable_vocab = '--no-vocabulary' in args
    args = [x for x in args if x != '--no-vocabulary']
    aliases = {'--lang': '--language', '--seconds': '--live-duration', '--out': '--output-dir'}
    args = [aliases.get(x.split('=', 1)[0], x.split('=', 1)[0]) + ('=' + x.split('=', 1)[1] if '=' in x else '') if x.startswith('--') else x for x in args]
    base = ['--device', 'auto', '--resume', '--progress', '--format', FORMATS]
    if not disable_vocab and vocab_path.is_file() and not any(x == '--vocabulary' or x.startswith('--vocabulary=') for x in args):
        base += ['--vocabulary', str(vocab_path)]
    if cmd in BATCH:
        base += ['--preset', BATCH[cmd]]
    elif cmd in ('live', 'draft'):
        source = args.pop(0) if args and args[0] in SOURCES else 'system'
        if args and not args[0].startswith('-'):
            raise ValueError('LIVE source must be system, mic or both.')
        base += ['--live', '--live-source', source, '--live-device', 'auto', '--preset', 'meeting']
        if cmd == 'draft':
            base += ['--no-final']
    else:
        if not args or args[0].startswith('-'):
            raise ValueError('Usage: stt recover SESSION [options]')
        session = args.pop(0)
        base += ['--recover-live', session, '--preset', 'meeting']
    return 'stt_plus', base + args


def main(argv=None):
    try:
        module, args = expand(list(sys.argv[1:] if argv is None else argv))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if module is None:
        print(HELP)
        return 0
    old = sys.argv
    try:
        sys.argv = [module, *args]
        return importlib.import_module(module).main() or 0
    finally:
        sys.argv = old


if __name__ == '__main__':
    sys.exit(main())
