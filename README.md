# ClipForge

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/platform-Windows-0078D4?logo=windows&logoColor=white)
![Workflow](https://img.shields.io/badge/workflow-local--first-2563EB)

ClipForge is a local Windows command-line workflow for preparing authorized video footage as short vertical clips. It combines source intake, highlight selection, transcription, captions, editing, quality review, and optional platform upload/submission helpers. It is designed to work locally; it is not a hosted service.

## Features

- Import local footage or permitted direct downloads, retaining source and rights evidence.
- Find non-overlapping highlights, transcribe speech, prepare captions, and render reviewable MP4 drafts.
- Review edits and run private upload tests before any permitted public publishing workflow.
- Track jobs, uploads, retries, and submission receipts locally, with safeguards for ambiguous platform responses.
- Use an optional local Chrome helper for campaign form submissions.

## Technology and architecture

| Area | Technologies |
|---|---|
| Runtime and API | Python 3.11+, Pydantic, HTTPX |
| Media | FFmpeg via `imageio-ffmpeg`, PyAV, NumPy |
| Speech | Faster Whisper with an existing local model |
| Windows integration | Command launchers, DPAPI-protected local credentials, optional Chrome extension |

`clips.py` is the command-line entry point. `app/` contains configuration, data access, media processing, campaign rules, publishing, and worker logic. `chrome-helper/` contains the optional browser extension; `tests/` contains automated checks. Runtime databases, imported footage, credentials, model files, and rendered media remain local and are excluded from Git.

```mermaid
flowchart LR
    Input[Authorized footage and campaign terms] --> Intake[Local source intake]
    Intake --> Select[Highlight selection and transcription]
    Select --> Edit[Caption and edit configuration]
    Edit --> Render[Local render and quality review]
    Render --> Human[Human approval]
    Human --> Optional[Optional private test or submission helper]
```

## Prerequisites and installation

Windows is the supported environment. Python 3.11 or newer is required; FFmpeg and speech models are managed locally. No Node.js installation is needed for the command-line workflow.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\Clips.cmd status
```

An existing sibling `ClipFlow` checkout can optionally supply the Python environment and default `models/whisper-tiny` model. Otherwise, install a compatible Faster Whisper model locally and set `CLIPS_WHISPER_MODEL` to its folder. Models are not downloaded automatically.

## Configuration and usage

The launcher resolves paths relative to this project, so the folder may be moved without editing absolute machine paths. Optional settings are `CLIPS_HOME` (local data/output root), `CLIPS_WHISPER_MODEL` (installed model directory), and `CLIPS_PORT` (local helper service port). Keep account configuration and credentials outside tracked files.

```powershell
.\Clips.cmd status
.\Clips.cmd run --help
.\Clips.cmd review --help
```

Copy `campaign.example.json` and fill it only with the terms and permissions for an actual campaign. Supply footage you are authorized to process, review the generated output and captions, and confirm the relevant platform and campaign rules before any upload. Private-test and live-publication behavior depends on your configured accounts and must be verified with those services; this repository does not claim that every account or platform workflow is currently connected.

The worker stores local records under `data/`, media under `media/`, and logs under `data/`. The `incoming/` folder is for local source files and is intentionally ignored by Git. Keep the computer awake while a local worker is running.

## Development

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

Tests use local fixtures and mocked platform responses. A live pilot additionally requires authorized source footage, correctly configured accounts, and human review. See the command help and `campaign.example.json` for supported options and the expected campaign shape.

## Current status and limitations

This is an actively developed local workflow. Speech recognition and media processing depend on local model/runtime availability; automatic transcription and heuristic highlight selection still need editorial review. Public publishing or campaign submission is not guaranteed by a successful local render. Never expose the local service on a public interface, commit credentials or session data, or treat synthetic examples and simulations as real campaign results.

## License

No project-level license is declared for ClipForge. Third-party dependency terms remain separate.
