# Fabrica

**The file tools you'd otherwise find on websites full of ads, run on your own computer.** Convert, compress,
upscale, transcribe and more, from one command or from Finder's right-click menu. Nothing is uploaded, and nothing
is ever overwritten.

![A noisy recording cleaned up, a small photo of the Moon upscaled, a scan made searchable, and captions burned into a video](docs/fabrica-demo-v2.gif)

*Real results: `fabrica voice`, `upscale`, `ocr` and `subtitles --burn`. Moon photo: NASA, Apollo 15 (AS15-82-11082),
public domain.*

## Why

Converting a photo, shrinking a video for email or getting the text out of a scan usually means a website: upload
your file, wait, dodge the ads, hit the size limit, find the "Pro" button. The engines doing the work underneath are
free and open source. Fabrica runs those same engines on your computer, with sensible defaults, so a private file
never leaves it, there's no limit, and it works offline.

| Tool | Does |
|---|---|
| `convert` | Any image, video, audio or document to another format (HEIC to JPG, Word to PDF, MOV to GIF…) |
| `compress` | Fits a video, image or PDF under a size: email, chat apps, upload limits |
| `clean` | Removes the hidden GPS location, camera, author and dates before you share a file |
| `upscale` | Makes an image 2–4 times bigger and sharper with AI |
| `cutout` | Removes the background behind a subject |
| `ocr` | Makes scans and photos of pages searchable, or gets their text |
| `transcribe` | Turns speech in audio or video into text, in any language Whisper knows |
| `subtitles` | Captions timed to the words, as .srt or burned into the video (vertical too) |
| `voice` | Cleans up speech: background noise and hum gone, volume even |

## Install

On a Mac, with [Homebrew](https://brew.sh): one line brings Fabrica and every engine it uses.

```sh
brew install adriandrotar/tap/fabrica
fabrica finder install    # optional: the tools in Finder's right-click menu
```

`brew upgrade` keeps it current. Word, Excel and PowerPoint to PDF also need LibreOffice
(`brew install --cask libreoffice`).

From source, on macOS or Linux, with Python 3.11 or newer. (On Linux, the background-removal and speech extras need
Python 3.14 or older for now: their engine, onnxruntime, isn't out for 3.15 yet.)

```sh
git clone https://github.com/adriandrotar/fabrica && cd fabrica
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
fabrica doctor        # what's installed, and the one line that installs the rest
```

## Use

```sh
fabrica                                 the tools, one line each
fabrica convert photo.heic jpg          photo.jpg next to it, upright as the phone showed it
fabrica convert *.heic jpg              many at once
fabrica convert report.docx pdf         laid out like Word
fabrica compress clip.mov 25MB          clip-25MB.mp4, small enough for email and as sharp as that allows
fabrica clean ~/Desktop/to-share        no GPS location, camera or author left in any of them; pixels untouched
fabrica upscale photo.jpg               photo@4x.jpg, bigger and sharper (-s 2 for twice the size)
fabrica cutout photo.heic --crop        photo-cutout.png: the subject on transparency
fabrica ocr scan.pdf                    scan-searchable.pdf: text you can search and copy anywhere
fabrica transcribe interview.m4a        interview.transcript.md, with a time at each paragraph
fabrica subtitles reel.mov --burn       reel-subtitled.mp4: captions timed to the words, drawn into the picture
fabrica voice interview.m4a             interview-clear.m4a: background noise and hum removed, the volume even
```

## In Finder (macOS)

```sh
fabrica finder install
```

![Right-click a photo, Quick Actions, Upscale…, choose the size, and the bigger photo appears next to it](docs/fabrica-finder-v2.gif)

Adds **Convert…**, **Compress…**, **Remove Hidden Data**, **Upscale…**, **Make Searchable**, **Transcribe**,
**Add Subtitles…** and **Clean Up Voice** to Finder's right-click menu, under Quick Actions. Each shows only
for files it can handle, asks in a native dialog where there's a choice, and says how it went in a notification:
click it to see the result. `fabrica finder remove` takes them away. Building the small helper that does this needs
Apple's command line tools, which Homebrew already installed.

macOS adds new Quick Actions switched off: turn them on in System Settings → General → Login Items & Extensions →
Finder (`fabrica finder install` opens it for you).

A Mac's Preview can read text in a scan as you look at it, but the file itself holds none: **Make Searchable** puts
the text in the PDF, so Spotlight finds it, and so does every other app, phone and website it goes to.

Every tool follows the same rules:

- The original is never touched, and nothing is overwritten: a taken name becomes `name (2).ext`.
- A result appears only once it's complete.
- One bad file doesn't stop a batch.
- Running a folder again only does the new files.

## Engines

Fabrica hands the real work to well-known open-source engines and never bundles them:

| Tool | Engine |
|---|---|
| convert | [libvips](https://www.libvips.org), [FFmpeg](https://ffmpeg.org), [Pandoc](https://pandoc.org), [LibreOffice](https://www.libreoffice.org) |
| compress | FFmpeg (two-pass H.264), libvips, [pikepdf](https://github.com/pikepdf/pikepdf) for PDFs |
| clean | Fabrica itself for photos (lossless), FFmpeg for video and sound, pikepdf for PDFs |
| upscale | [Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN) (downloads the first time, 50 MB; macOS and x86 Linux only, as it has no build for Linux on ARM) |
| cutout | Apple's Vision on a Mac; [rembg](https://github.com/danielgatis/rembg) on Linux (`pip install "fabrica[cutout]"`) |
| ocr | [Tesseract](https://github.com/tesseract-ocr/tesseract) |
| transcribe, subtitles | Whisper: [whisper.cpp](https://github.com/ggml-org/whisper.cpp) on a Mac, [faster-whisper](https://github.com/SYSTRAN/faster-whisper) on Linux (`pip install "fabrica[speech]"`); the model downloads the first time, 1.6 GB |
| voice | [DeepFilterNet](https://github.com/Rikorose/DeepFilterNet) (downloads the first time, 30 MB) |

`fabrica doctor` shows what's missing and the line that installs it. Downloaded models are checked against a known
checksum before they're used.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT. See [LICENSE](LICENSE).
