# A.Idio Book

*[Leia em português](README.pt-BR.md)*

An **offline** audiobook player for Windows. Point it at a folder of books
(`.pdf` / `.epub` / `.txt`), it sorts out what can be narrated, and when you
press play it **reads the book aloud** with a local text-to-speech engine —
highlighting where you are in the text, with speed control, voice choice,
pause/resume and MP3 export.

No internet connection needed. No LLM. No account. The voice models ship
inside the installer. The only optional exception is the update check
(Settings, **off by default**): when you turn it on, the app asks GitHub for the
latest version number and nothing else — no personal data is sent and nothing is
downloaded automatically.

## Features

- **Library scan** of local or network folders, with a classifier that hides
  comics, art books and scans without a text layer, so the list only shows
  books that can actually be narrated.
- **PDF cleanup by heuristics**: running headers and footers, page numbers,
  hyphenation, drop caps and justified text are rebuilt into clean paragraphs.
- **Natural voices** for Brazilian Portuguese and English (Kokoro-82M, plus one
  Piper English voice), picked per sentence by detected language.
- **Picks up where you stopped**, marks chapters and books as read, and
  underlines the sentences you have already heard.
- **Stays out of the way**: thread cap, low process priority and a pre-render
  that pauses itself when the machine is busy — made for a PC that also renders
  3D and edits video.
- **MP3 export** of finished chapters, and a "prepare the whole book" queue.
- **Phone connection** (off by default, desktop side only for now — the
  phone app is still in development): pair a phone on the same home network
  by QR code, then browse the library, control playback, or move the audio to
  the phone ("Listening on…" / "Listen here"). LAN only, TLS with the PC's
  certificate pinned in the QR, and the phone only ever sees the catalog —
  never folders or settings.
- Accessible UI: keyboard navigation, screen-reader announcements, adjustable
  font size and high contrast.

The interface and the user manual ([LEIA-ME.txt](LEIA-ME.txt)) are in
Brazilian Portuguese; so are most code comments.

## Install

Download `A.Idio Book Setup <version>.exe` from
[Releases](https://github.com/Nakamizake/A.Idio-Book/releases) and run it.
To update, run the newer installer over the same folder: your library,
progress and saved MP3s (in the `dados\` folder) are kept.

The installer is **not code-signed**, so Windows SmartScreen will warn about it.
Each release lists the installer's SHA-256; you can check your download with:

```powershell
Get-FileHash ".\A.Idio.Book.Setup.1.4.0.exe"
```

Requirements: Windows 10/11 64-bit (tested on Windows 11), about 700 MB of disk for the program plus
the audio cache (limit adjustable in the app, 8 GB by default).

## Run from source

Needs **Python 3.11** (3.14 is too new for the `onnxruntime`/`PyMuPDF` wheels).

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
scripts\get_voices.ps1     # downloads the voice models (~1 GB), SHA-256 checked
python main.py ui          # the app window
python main.py --help      # CLI: scan, dump, render, play
```

Tests and lint: `pytest` and `ruff check .`. The suite is headless — no sound
card needed.

## Build the installer

Needs [Inno Setup 6](https://jrsoftware.org/isinfo.php) on top of the above.

```powershell
scripts\build.ps1          # tests -> PyInstaller -> smoke test -> Inno Setup
scripts\build.ps1 -SoExe   # executable only, for quick iteration
```

The version comes from `aidiobook/__init__.py`. Output:
`build\A.Idio Book Setup <version>.exe` (~520 MB).

## Configuration

Three YAML files in `config/`. Every field has a default in code, so deleting a
key never breaks the app. Changes made in the app's settings screens are saved
as a separate user layer, leaving these files untouched.

| File | Controls |
|---|---|
| `app.yaml` | book folders, ignored folders, library filters, accessibility |
| `voice.yaml` | engine and voice **per language** (pt / en), speed, output device |
| `performance.yaml` | threads, process priority, CPU throttle, cache limit, GPU |

## License

[GNU AGPL-3.0](LICENSE). The app bundles copyleft components (PyMuPDF under
AGPL-3.0; piper-tts, phonemizer-fork and espeak-ng under GPL-3.0); see
[licencas/](licencas/) for the full texts and the list of components.
