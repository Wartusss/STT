# Sovereign Transcription Toolkit

Sovereign Transcription Toolkit is an open-source Windows application for transcribing audio and video. It runs on your computer, so you do not need to upload recordings to a transcription service or pay for an API.

Built for interviews, meetings, conferences and other recordings that need to be turned into text.

## Interface language

English is the default interface language. To switch to Ukrainian, open **Settings → GUI language (after restart)**, select **Українська**, save and restart the desktop app. In the HTML editor, use the language menu to switch immediately. Audio language detection remains automatic unless you choose a language. The command line and technical logs are in English.

## Features

- Transcription with Whisper and WhisperX, including timestamps.
- Automatic speaker diarisation with Pyannote.
- Live transcription of microphone and system audio, separately or together.
- GPU acceleration with NVIDIA CUDA and CPU processing where supported.
- A desktop interface with light and dark themes. English is the default; Ukrainian is available in Settings.
- A custom vocabulary for names and technical terms.
- An offline HTML editor for reading and editing transcripts, with English and Ukrainian interfaces.
- Batch processing, checkpoints and recovery of interrupted recordings.

Export formats: Markdown, HTML, TXT, SRT, JSON, DOCX, XLSX, VTT, CSV and ASS.

## Installation

### Requirements

- 64-bit Windows and Python 3.11, with the Python launcher and Tkinter.
- An NVIDIA GPU and a driver compatible with CUDA 12.8 for the included installer. An 8 GB GPU was used during development; memory needs depend on the model and settings.
- A shared FFmpeg build with FFmpeg, FFprobe and its DLLs. FFmpeg 7.1.1 full shared was used during development.
- Free disk space for Python packages, model downloads, cache and recordings. Allow at least 20 GB to get started; actual use varies.
- Internet access for installation, model downloads and initial authentication.

### 1. Download the project

On GitHub, select **Code → Download ZIP**, or download the source archive from **Releases**. Extract it into a new folder, preferably outside a cloud-synced directory.

Install [Python 3.11](https://www.python.org/downloads/windows/) and the appropriate [NVIDIA driver](https://www.nvidia.com/en-us/drivers/).

Download a full **shared** Windows build of [FFmpeg](https://www.gyan.dev/ffmpeg/builds/). Extract the whole build into a folder named `ffmpeg-shared` inside the project. Keep the DLLs alongside `ffmpeg.exe` and `ffprobe.exe`.

The layout should look like this (the FFmpeg build folder name may differ):

```text
sovereign-transcription-toolkit/
    stt.cmd
    setup.ps1
    ffmpeg-shared/
        ffmpeg-7.1.1-full_build-shared/
            bin/
                ffmpeg.exe
                ffprobe.exe
                avcodec-*.dll
```

### 2. Install the dependencies

Open PowerShell in the project folder and run:

```powershell
.\stt.cmd setup -FreshCUDA
```

The installer creates a Python virtual environment and installs PyTorch, the transcription libraries and the Qt interface. It does not install GPU drivers or FFmpeg. The installation can take several minutes.

### 3. Enable speaker diarisation (optional)

Speaker diarisation needs access to the [Pyannote Community-1 model](https://huggingface.co/pyannote/speaker-diarization-community-1). Create a free Hugging Face account, accept the model's access conditions and create a read token in [Access Tokens](https://huggingface.co/settings/tokens).

Sign in locally:

```powershell
.\.venv\Scripts\hf.exe auth login
```

Paste the token when prompted. If the model cannot access your saved login, run these commands in the same PowerShell session before starting the application:

```powershell
$secret = Read-Host "Hugging Face read token" -AsSecureString
$env:HF_TOKEN = [System.Net.NetworkCredential]::new('', $secret).Password
Remove-Variable secret
```

Do not add your token to the source code or upload it to GitHub. You can skip this step if you only need transcription without speaker labels.

### 4. Open the application

```powershell
.\stt.cmd doctor
.\stt.cmd
```

You can also double-click `stt.cmd`. The first transcription downloads the selected model. Once the required models are cached, processing can work offline.

The included installer targets NVIDIA CUDA. CPU processing is available in the application, but a separate CPU-only installation has not been tested. Clean Windows installation is also not yet independently verified.

## Quick start

### Transcribe a recording

In **Files**, add an audio or video file, select a profile and start the queue. Choose `meeting` if you want speaker labels. Leave the number of speakers empty if it is unknown.

Or run the following commands from the project folder:

```powershell
.\stt meeting "recording.m4a"
```

For transcription without speaker labels:

```powershell
.\stt file "recording.m4a"
```

To process a folder, create an `input` folder in the project and put your recordings there:

```powershell
.\stt meeting
```

Results are saved in `transcripts` by default.

### Record a meeting live

Open **LIVE**, choose a source and start recording. The application produces a draft as you speak. When you stop, it can produce a more detailed transcript with speaker labels.

```powershell
.\stt live both
```

Use headphones to reduce echo when recording both sources. System recording captures the selected playback device, not one specific application. Stop with Ctrl+C in the terminal or the Stop button in the interface. Only record conversations when you have the necessary permission.

### Use the vocabulary

Open **Vocabulary** and add terms with common recognition errors:

```text
WhisperX = Whisper X | Whisper-X
```

Save the vocabulary and enable it for transcription. Exact aliases can be corrected automatically. Uncertain matches remain suggestions, and original transcripts are preserved.

### Review a transcript

Open **Results** and select a transcript, or open `transcript.html` in your browser. The editor supports searching, editing and audio playback (attach the audio manually if necessary). Export your edits to save them.

## Commands

Run these from the project folder in PowerShell. Use `.\stt.cmd` if `.\stt` is not recognised.

| Command | Action |
| --- | --- |
| `.\stt` | Open the desktop application |
| `.\stt file [path]` | Accurate transcription without speaker labels |
| `.\stt fast [path]` | Faster transcription |
| `.\stt meeting [path]` | Transcription with speaker labels |
| `.\stt conference [path]` | Transcription with speakers and chapters |
| `.\stt live` | Record system audio |
| `.\stt live mic` | Record microphone audio |
| `.\stt live both` | Record both sources |
| `.\stt draft both --seconds 60` | Test live recording for one minute without final processing |
| `.\stt recover SESSION` | Recover a stopped LIVE session |
| `.\stt vocab` | Edit the vocabulary |
| `.\stt apply` | Apply the vocabulary to existing transcripts |
| `.\stt rebuild` | Rebuild HTML transcripts from JSON |
| `.\stt devices` | List audio devices |
| `.\stt doctor` | Check the installation |
| `.\stt audit` | Check disk usage without deleting files |
| `.\stt version` | Show the version |
| `.\stt legacy` | Open the classic interface |
| `.\stt help` | Show shortcuts |
| `.\stt raw --help` | Show all advanced options |

For example, to specify Ukrainian and an NVIDIA GPU:

```powershell
.\stt meeting "recording.m4a" --lang uk --device cuda
```

For offline use after downloading all required models:

```powershell
.\stt file "recording.m4a" --offline
```

## Updating

Close the application and back up your project. Extract the new source files into the existing folder. Keep your virtual environment, models, FFmpeg, vocabulary, settings and transcripts.

For an existing installation without the Qt interface:

```powershell
.\stt ui
```

To update existing HTML transcripts without running speech recognition again:

```powershell
.\stt rebuild
```

This uses compatible transcript JSON files, backs up previous HTML files and leaves the JSON and audio unchanged.

## Troubleshooting

| Problem | What to check |
| --- | --- |
| Python not found | Install Python 3.11 with the launcher; run `py -3.11 --version`. |
| FFmpeg or TorchCodec error | Check that FFmpeg is a shared build and its DLLs are present. Run `.\stt doctor`. |
| CUDA unavailable | Check the NVIDIA driver and run `.\stt doctor`. |
| Hugging Face access denied | Check model access conditions and your read token. |
| Windows symlink permission error | Enable Developer Mode if appropriate for your device, then retry the download. |
| No audio in LIVE | Run `.\stt devices`, check the playback device and microphone permissions. |
| GPU out of memory | Try a smaller model or reduce `--batch-size`. |
| Qt interface unavailable | Run `.\stt ui` or use `.\stt legacy`. |

## Privacy and limitations

Audio is processed locally. Model downloads and authentication use the internet. Other software, such as cloud sync, may still upload files stored in synced folders.

Transcripts may contain errors, especially with overlapping speakers, poor audio or language changes. Speaker labels are estimates, not verified identities. Review important transcripts before relying on them. LIVE pause and continuous waveform display are not supported.

## Contributing

Issues and pull requests are welcome. Use non-sensitive sample recordings when reporting bugs. Do not upload private recordings, transcripts, vocabulary, settings, credentials, caches or models.

## Licence

The project source code is available under the [MIT License](LICENSE). Dependencies and models have their own licences and access conditions. This repository does not distribute their binaries or model weights.

Created by Wartus · [Telegram](https://t.me/wartus)
