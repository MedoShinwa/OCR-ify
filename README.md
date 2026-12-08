# OCR-ify

**Turn any PDF or scanned image into a clean, printable A4 PDF on your own PC.**
OCR-ify reads documents with IBM's **Granite Docling V2 500M** vision-language model, running in
**llama.cpp on your GPU through Vulkan** (or on the CPU). [Docling](https://github.com/docling-project/docling)
then turns the result into a document, and OCR-ify lays the full content (text, headings, lists, tables,
figures, formulas, code) out again on tidy A4 pages. You can also get a condensed **summary** PDF.

Everything runs locally. It's built for a small Windows 11 PC such as an Intel N100 mini-PC.

![OCR-ify main window](docs/screenshot.png)

| What you get | |
|---|---|
| ![A rendered A4 page](docs/sample-output.png) | **Printable A4 PDF:** reflowed text with real headings, a clickable table of contents and PDF bookmarks, tables rebuilt as tables (merged cells and repeated header rows included), figures with captions, formulas cropped from the original page, page numbers.<br><br>**Summary A4 PDF:** "Key points" plus a condensed version of each section (you choose 10–60% of the text), with tables and figures kept.<br><br>**Extras:** Markdown, HTML and Docling JSON exports.<br><br>**Languages:** Unicode fonts with per-paragraph fallback. Arabic and other right-to-left text is shaped and ordered correctly. |

---

## Engines

| Engine | What it is | Memory while converting* |
|---|---|---|
| **Granite Docling V2 500M · llama.cpp** (default) | The 500M model as GGUF in a bundled `llama-server`, on your **GPU via Vulkan** or on the CPU. Choose 8-bit (most accurate) or 4-bit (smallest and fastest). | roughly 1–1.5 GB in total |
| Granite Docling V2 500M · PyTorch | The same model through PyTorch, on the CPU, in float32. A fallback. | roughly 2.7–3 GB |
| Fast | Docling's layout model, TableFormer and RapidOCR. Seconds per page, and good for long or born-digital PDFs. | roughly 1–1.5 GB |

\* Estimates. The top bar of the app shows the real number for your PC.

**Free memory after each conversion** is on by default (Advanced). When a conversion ends, OCR-ify unloads
the model and stops `llama-server`, so the app drops back to a few hundred MB. Turn it off to keep the model
loaded, so the next conversion starts faster.

### About the GPU on an Intel N100

* On an N100 the GPU has no memory of its own. "Shared GPU memory" in Task Manager is your normal RAM, so
  running on the GPU moves memory into that column rather than saving it. What saves memory is the
  8-bit or 4-bit model, and that helps on the CPU too.
* **Whether the GPU is faster than the CPU on an N100 isn't known yet.** The integrated graphics is small and
  shares memory bandwidth with the CPU. OCR-ify shows **seconds per page and the device** after each
  conversion (for example `41.2 s/page on Intel(R) UHD Graphics (Vulkan0)`). Try *Run on: GPU* and
  *Run on: CPU* on the same page and keep whichever is faster.
* If no Vulkan GPU is found, OCR-ify says so and uses the CPU. Updating the Intel graphics driver usually
  fixes that.

### About llama.cpp support for this model

Granite Docling V2 is brand new. Its llama.cpp support currently lives in an open pull request,
[ggml-org/llama.cpp#33607](https://github.com/ggml-org/llama.cpp/pull/33607), which isn't merged yet.
The GitHub build therefore compiles llama.cpp from that pull request by default. It converts IBM's
official weights to GGUF with that exact version, and **tests a real conversion through it before
packaging**. Once the change is merged, build from `master` or a release tag instead (see the
`llama_ref` input below).

That llama.cpp version always uses the model's standard reading mode. The "high detail" mode for dense
pages isn't available there yet; it's available in the PyTorch engine (Advanced).

---

## Build it on GitHub (no tools needed on your PC)

1. **Create a repository** on GitHub, for example `OCR-ify`. Make it **public**, because the build
   artifacts are large (about 1.5 GB each). Private repositories on the free plan only get 500 MB of
   artifact storage.
2. **Push this folder's contents**, including the hidden `.github` folder:
   ```bash
   git init && git add . && git commit -m "OCR-ify"
   git branch -M main
   git remote add origin https://github.com/<you>/OCR-ify.git
   git push -u origin main
   ```
   (GitHub Desktop works too. If you upload through the web page, check that `.github/workflows/build-windows.yml` arrived.)
3. The **Actions** tab runs **Build OCR-ify for Windows** (about 45–70 minutes). It runs four jobs:
   * **Tests:** unit tests on Linux.
   * **llama.cpp for Windows:** builds `llama-server` with Vulkan and every CPU variant.
   * **llama.cpp model:** converts IBM's Granite Docling V2 500M to GGUF (8-bit and 4-bit), then converts
     a real page with it as a test.
   * **Windows app:** builds the bundle, converts a real page with the bundled llama.cpp (CPU, since
     GitHub machines have no GPU), and makes the installer.
4. Open the finished run and download an **artifact**:
   * `OCR-ify-…-setup`: a per-user installer (no admin rights needed), **or**
   * `OCR-ify-…-portable`: unzip anywhere and double-click **`OCR-ify.exe`**.
5. **Release page:** create a release with a tag like `v1.0.0` (Releases → Draft a new release).
   The workflow attaches the installer and the zip.

**Manual run options** (Actions → Build OCR-ify for Windows → Run workflow):

| Input | Use |
|---|---|
| `llama_ref` | Which llama.cpp to build. Default `refs/pull/33607/head`. After the pull request is merged, use `master` or a release tag such as `b9000`. |
| `bundle_pytorch_models` | Also bundle the PyTorch and Fast-engine models (+1.5 GB), so those engines work offline from the first run. |
| `allow_llama_test_failure` | Still build the app if the real-model llama.cpp test fails. The PyTorch and Fast engines would still work. |

If a build fails, open the failed step: the llama.cpp steps print the model's output and the server log.

### First start on Windows

* The app isn't code-signed, so SmartScreen may say *"Windows protected your PC"*. Click
  **More info → Run anyway**.
* OCR-ify opens in its own Edge window. Behind it is a local web server on `http://127.0.0.1:7865`,
  reachable only from your PC.
* The llama.cpp model is **bundled**, so nothing needs downloading. The PyTorch and Fast engines download
  their models on first use (or use **Advanced → Download …**).

---

## Using OCR-ify

1. **Drop a PDF or an image** (PNG, JPG, TIFF including multi-page, BMP, WEBP).
2. **Pick the engine.** For llama.cpp, choose **Run on: GPU (Vulkan) / CPU** and **Model: 8-bit / 4-bit**.
3. Choose **pages** (try a short range first to see your speed), the **outputs** (printable and/or summary,
   plus exports) and the **A4 layout**: font size, sans or serif, 1 or 2 columns, margins, images and tables
   on or off, contents page, justified text, original page breaks, grayscale images to save ink.
4. Click **Convert**. You'll see live progress per page, an ETA, the speed, memory use and an activity log,
   and you can cancel between pages.
5. **Preview, Print, Download**, or **Open folder**. Results go to `Documents\OCR-ify\<file name>\`.
6. **Re-layout last result** applies new Output and A4 settings without running the model again, which takes seconds.

### About the summary

The summary is **extractive**: OCR-ify picks the most informative sentences (word-frequency scoring, a boost
for each section's opening, duplicates removed) and keeps them in their original order, under a "Key points"
list. No sentence is rewritten, so nothing is invented. Granite Docling converts documents; it doesn't write
summaries.

---

## Run from source (Windows, macOS, Linux)

Requires Python 3.10–3.13.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      Linux/macOS: source .venv/bin/activate
pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu   # Linux: small CPU build
pip install -r requirements.txt
python -m ocrify              # starts the GUI
```

For the **llama.cpp engine** from source you need a `llama-server` that supports Granite Docling V2 (build
the pull request), plus the GGUF files:

```bash
git clone https://github.com/ggml-org/llama.cpp && cd llama.cpp
git fetch origin pull/33607/head:granite-docling && git checkout granite-docling
cmake -B build -DGGML_VULKAN=ON -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_OPENSSL=OFF   # needs the Vulkan SDK
cmake --build build --config Release -j --target llama-server
```

Then put `llama-server` in an `llama/` folder next to `ocrify/` (or set `OCRIFY_LLAMA_SERVER`). For the
GGUF files, either run `python -m ocrify download-models --llama` (a community conversion), or convert IBM's
weights yourself exactly as `.github/workflows/build-windows.yml` does, into `models/gguf/` (or set
`OCRIFY_GGUF_DIR`).

### Command line

```bash
python -m ocrify convert report.pdf --summary --markdown            # llama.cpp, GPU if available
python -m ocrify convert scan.jpg --device cpu --quant q4           # llama.cpp on CPU, 4-bit model
python -m ocrify convert book.pdf --engine fast --from 10 --to 20   # fast engine, page range
python -m ocrify convert page.png --engine vlm                      # PyTorch engine
python -m ocrify download-models --llama                            # GGUF files (community conversion)
python -m ocrify selftest                                           # check the install, list GPUs
python -m ocrify --help
```

The command line always prints seconds per page, the device used and the memory used.

### Build the Windows bundle yourself

On Windows with PowerShell, after building llama.cpp and making the GGUF files:

```powershell
pwsh packaging/windows/build_portable.ps1 -LlamaDir <folder with llama-server.exe + DLLs> -GgufDir <folder with *.gguf>
iscc /DAppVersion=1.0.0 packaging\windows\OCR-ify.iss      # optional installer (Inno Setup 6)
```

---

## Where things live

| What | Portable zip | Installer |
|---|---|---|
| App, Python runtime, `llama/` (llama-server), `models/gguf/` | the unzipped folder | `%LOCALAPPDATA%\Programs\OCR-ify` |
| Downloaded models, caches, settings, logs | `<folder>\data` | `<install folder>\data` |
| Your converted PDFs | `Documents\OCR-ify` (change it in Advanced) | same |

Running from source keeps data in `%LOCALAPPDATA%\OCR-ify` (or `~/.local/share/ocrify`). Set `OCRIFY_HOME`
to use another folder.

## Troubleshooting

* **"No Vulkan GPU found":** update the Intel graphics driver (it provides Vulkan), then restart OCR-ify.
  Meanwhile llama.cpp runs on the CPU.
* **A llama.cpp conversion fails:** the error shows the end of `data\logs\llama-server.log`. Try
  *Run on: CPU*, or the PyTorch engine.
* **Nothing opens:** run `OCR-ify-console.bat` to see messages, or open `http://127.0.0.1:7865` in a browser.
  Logs are in `data\logs\ocrify.log`.
* **"DLL load failed" (PyTorch) or llama-server won't start:** install the
  [Microsoft Visual C++ Redistributable (x64)](https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist).
  The bundle already ships these DLLs, so this should be rare.
* **Out of memory:** use the 4-bit model, keep "Free memory after each conversion" on, or convert fewer pages
  at a time.
* **A result PDF is open in a viewer:** OCR-ify writes the new result to a `(2)` folder instead of failing.

## Project layout

```
ocrify/
  __main__.py        CLI + GUI launcher (Edge app window)
  server.py          local Flask/Waitress server (127.0.0.1 only, session token)
  jobs.py            background queue: progress, ETA, speed, cancel, re-layout, memory freeing
  engine.py          Docling converters: llama.cpp (via Docling's API engine), PyTorch VLM, Fast
  llama.py           llama-server process manager: GPU detection, start/stop, GGUF lookup
  models.py          model status + downloads
  options.py         all conversion/layout options
  render/            DoclingDocument -> A4 PDF (layout, summary, RTL text, fonts, crops)
  static/            the web UI (HTML/CSS/JS, no external CDNs)
packaging/windows/   portable bundle script, launcher (C#), installer (Inno Setup), icon
.github/workflows/   CI: tests, llama.cpp + GGUF builds, real-model tests, Windows app, releases
tests/               pytest suite, including a fake llama-server (no models needed)
```

## Credits and licenses

* OCR-ify: MIT (see `LICENSE`).
* [Granite Docling V2 500M](https://huggingface.co/ibm-granite/granite-docling-v2-500m) (Apache 2.0) by IBM.
* [llama.cpp](https://github.com/ggml-org/llama.cpp) (MIT) by the ggml authors; Granite Docling V2 port by
  its pull request's author. The license ships in `llama/LICENSE-llama.cpp.txt`.
* [Docling](https://github.com/docling-project/docling) (MIT) by IBM Research and the Docling contributors.
* ReportLab (BSD), pypdfium2 (Apache 2.0 / BSD), Flask and Waitress, python-bidi, arabic-reshaper, Pyphen, psutil.
