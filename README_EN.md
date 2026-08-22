# Umi-OCR MCP Server

[简体中文](README.md) | English

Expose the local OCR capability of [Umi-OCR v2](https://github.com/hiroi-sora/Umi-OCR) to AI Agents (Hermes, Claude Code, Codex, etc.) via the MCP protocol.

Automatically launches the Umi-OCR process — no manual service startup required.

## Directory Structure

```
Umi-OCR-MCP/
├── server.py          # MCP server (core)
├── pyproject.toml     # Dependency declaration (auto-installed by uv run)
├── requirements.txt   # pip dependency declaration (alternative)
├── config.yaml        # Hermes config integration template
└── README.md
```

## Prerequisites

| Dependency | Notes |
|------|------|
| Umi-OCR v2.1.5+ | Download the **Paddle edition (recommended)** from [umi-ocr.com](https://umi-ocr.com/zh-CN/download); after installing, enable the HTTP API (Settings -> Service -> Enable HTTP API; default port 1224) |
| Python 3.11+ | Managed via uv recommended |
| uv | Package manager for `uv run` auto-installation |

## Quick Start

### 1. Confirm the Umi-OCR path

Default path: `YOUR_UMI_OCR_PATH\Umi-OCR.exe`

If different, set the `UMI_OCR_EXE` environment variable.

> Windows note: when the path contains non-ASCII characters/spaces/special chars, escape it correctly in YAML and environment variables.

### 2. Test the MCP service

```bash
cd YOUR_PROJECT_PATH\Umi-OCR-MCP
uv run server.py
```

The first `uv run` reads `pyproject.toml`, creates a temporary virtual environment, and installs the `mcp` and `requests` dependencies.

### 3. Integrate with Hermes Agent

Merge the contents of `config.yaml` into Hermes's `config.yaml` under the `mcp_servers` section:

```yaml
mcp_servers:
  umi-ocr-mcp:
    command: uv
    args:
      - run
      - --directory
      - YOUR_PROJECT_PATH/Umi-OCR-MCP
      - YOUR_PROJECT_PATH/Umi-OCR-MCP/server.py
    env:
      UMI_OCR_URL: "http://127.0.0.1:1224/api/ocr"
      UMI_OCR_EXE: "YOUR_UMI_OCR_PATH\\Umi-OCR.exe"
```

> Key point: the `--directory` argument tells uv where to find `pyproject.toml` — **it cannot be omitted**. Without it, uv can't resolve dependencies and fails with ModuleNotFoundError.

> Path format: forward slashes preferred (`D:/path/to/`). Backslashes need escaping in YAML (`D:\\path\\to\\`).

## How It Works

```
AI Agent -> MCP stdio -> server.py
  1. Check whether port 1224 is open
  2. Not open -> auto-launch Umi-OCR.exe (exponential backoff, up to 30s)
  3. Open -> call the HTTP API to recognize images
  4. OCR text -> confidence filtering (>0.85)
  5. Light post-processing (common OCR typo fixes)
  6. Return plain text to the Agent
```

### Service keep-alive

Every `extract_text_umi_v2` call checks the port automatically. If the Umi-OCR process dies unexpectedly, the next call relaunches it — no manual intervention needed.

### Post-processing rules

Built-in regex replacements fix unambiguous common OCR errors (ambiguous noise is left untouched):

| Original | Corrected |
|------|------|
| packspace | backspace |
| AMDV | AMD-V |
| Windows102004 | Windows 10 2004 |
| 打并 | 打开 |
| 重新新 | 重新 |

Post-processing fixes only **certain** OCR noise; anything outside the rules is returned as-is for AI reading comprehension.

## FAQ

### ModuleNotFoundError: No module named 'requests'

`uv run` uses an isolated environment that cannot see global packages.

**Fix**: the project ships with `pyproject.toml`; make sure to launch with `uv run --directory <project-dir>` so uv installs dependencies automatically.

### Umi-OCR startup timeout

- Check that the `UMI_OCR_EXE` path is correct
- First launch loads PaddleOCR models; slower machines may need 15–30 seconds
- Enable "start with Windows" / "minimize to tray" in Umi-OCR settings to avoid waiting each time

### API error codes

Umi-OCR v2 API format:

```
POST /api/ocr
{"base64": "<base64 string>"}
```

Response:

```json
{"code": 100, "data": [{"text":"...","score":0.99}], "msg":"success"}
```

- code=100: success
- code=300: Base64 decode failed (an array was passed instead of a string)
- code=802: missing base64 field

### Deploying on another machine

1. Install uv
2. Install Umi-OCR (Paddle edition from [umi-ocr.com](https://umi-ocr.com/zh-CN/download)) and enable the HTTP API (port 1224)
3. Update default paths in `config.yaml` and `server.py`
4. Confirm port 1224 is not occupied
5. First `uv run` needs network access to download dependencies

## API Reference

### Tool Overview

| Tool | Purpose | Category | Token profile |
|------|------|------|-----------|
| `quick_ocr_status` | Minimal service status | Check | ~5 chars output |
| `check_ocr_status` | Full service status | Check | ~200 chars output |
| `extract_text_umi_v2` | Single-image OCR | Core | Standard output |
| `ocr_image_base64` | Direct Base64 OCR | Core | No file-writing step |
| `ocr_batch` | Multi-image batch OCR | Batch | Many images per call |
| `ocr_directory` | Directory-scan batch OCR | Batch | No listing + manifest building |
| `ocr_pdf_page` | Direct single-PDF-page OCR | PDF | No render + save step |

### quick_ocr_status

Minimal status check for high-frequency polling.

```
Parameters:
  none

Returns:
  "running" | "stopped" | "error: ..."
```

**Token comparison**: ~5 chars vs ~200 chars for `check_ocr_status` — saves 97%.

### check_ocr_status

Full service status information.

```
Parameters:
  none

Returns:
  running state, listen address, API endpoint, executable path
```

### extract_text_umi_v2

OCR text extraction from a local image. Built-in paragraph merging and confidence filtering.

```
Parameters:
  file_path: str              -- absolute image path (required)
  is_handwritten: bool        -- handwritten notes? default False

Returns:
  str                         -- recognized text, or an error message
```

### ocr_image_base64

Extract text directly from a Base64-encoded image, skipping the file-writing step.

```
Parameters:
  image_base64: str           -- Base64 string (data URL prefix accepted)
  is_handwritten: bool        -- handwritten notes? default False

Returns:
  str                         -- recognized text, or an error message
```

### ocr_batch

Batch-OCR multiple local images in one call.

```
Parameters:
  file_paths: List[str]       -- list of absolute image paths
  is_handwritten: bool        -- handwritten notes? default False

Returns:
  str                         -- divider-separated results in input order
```

### ocr_directory ⭐ new in v1.1

Scan a directory for all images and batch-OCR them. Recursive mode covers subdirectories.

```
Parameters:
  directory_path: str         -- absolute directory path (required)
  extensions: str             -- comma-separated extensions, default "png,jpg,jpeg,bmp,webp"
  recursive: bool             -- recurse subdirectories? default False
  is_handwritten: bool        -- handwritten notes? default False
  confidence_threshold: float -- confidence threshold, default 0.85

Returns:
  str                         -- compact format: [total] + filename + text
```

### ocr_pdf_page ⭐ new in v1.1

Render a specific PDF page as an image and OCR it in one step. Requires PyMuPDF.

```
Parameters:
  pdf_path: str               -- absolute PDF path (required)
  page_number: int            -- page number (1-based), default 1
  is_handwritten: bool        -- handwritten notes? default False
  dpi: int                    -- render resolution, default 200
  confidence_threshold: float -- confidence threshold, default 0.85

Returns:
  str                         -- recognized text, or an error message
```

### Confidence Threshold Guide

All OCR tools filter low-quality results internally via `confidence_threshold`. Control it directly via the exposed parameters:

| Scenario | Recommended threshold | Notes |
|------|---------|------|
| Clean print | 0.90+ | Maximum precision; prefer misses over noise |
| Standard documents | 0.85 (default) | Precision/recall balance |
| Scanned workbooks | 0.70-0.80 | Uneven paper quality needs tolerance |
| Handwritten notes | 0.60-0.75 | Handwriting recognition is inherently lower-yield |

## MCP Prompts

The MCP protocol supports **Prompts** — predefined fixed instruction templates.
Agents fetch them via the dedicated `get_prompt(name)` tool and receive standardized step-by-step workflow instructions.

server.py ships with 3 built-in Prompts covering the most common OCR scenarios.

### Calling in Hermes

After restarting the MCP connection, Hermes registers the `mcp__umi_ocr__get_prompt` tool:

```
# List available prompts
mcp__umi_ocr__list_prompts()

# Fetch a specific prompt
mcp__umi_ocr__get_prompt(name="ocr-workflow-quick")
```

Prompts return **instruction text** (not execution results). The Agent reads them and calls the corresponding Tools to perform the actual OCR.

---

### ocr-workflow-quick

**Standard workflow for quick single-image OCR.**

| Step | Action | Tool |
|------|------|------|
| 1 | Confirm service online | `quick_ocr_status` |
| 2 | Extract text | `extract_text_umi_v2(file_path)` |
| 3 | Poor quality → retry with lower threshold | `extract_text_umi_v2(..., confidence_threshold=0.65)` |

For: screenshots, single exam photos, whiteboard shots.

---

### ocr-workflow-pdf

**Standard workflow for page-by-page PDF OCR.**

| Step | Action | Tool |
|------|------|------|
| 1 | Confirm service online | `quick_ocr_status` |
| 2 | Probe quality on page 1 | `ocr_pdf_page(pdf_path, page_number=1)` |
| 3 | Blurry text → raise DPI to 300 | `ocr_pdf_page(..., dpi=300)` |
| 4 | Missing characters → lower threshold to 0.70 | `ocr_pdf_page(..., confidence_threshold=0.70)` |
| 5 | Quality OK → extract page by page | loop `ocr_pdf_page(pdf_path, page_number=N)` |

For: scanned past-exam PDFs, e-textbooks, papers.

---

### ocr-workflow-batch

**Standard workflow for batch OCR of whole books/exam sets.**

| Step | Action | Tool |
|------|------|------|
| 1 | Confirm service online | `quick_ocr_status` |
| 2 | Scan directory for all images | `ocr_directory(dir, recursive=true)` |
| 3 | Spot-check 2–3 results | human or agent judgment |
| 4 | Individual failures → retry alone | `extract_text_umi_v2(path, confidence_threshold=0.65)` |
| 5 | Assemble full document | merge sorted by filename |

For: whole textbooks scanned page-by-page as images, multi-page exam collections.
