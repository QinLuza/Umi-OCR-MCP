import socket
import subprocess
import time
import os
import logging
import re
import base64
from urllib.parse import urlparse
from typing import List

import fitz  # PyMuPDF — PDF 页面渲染
import requests
from mcp.server.fastmcp import FastMCP

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=__import__("sys").stderr,
)
log = logging.getLogger("umi-ocr-mcp")

# -- 配置 --------------------------------------------------
UMI_URL = os.getenv("UMI_OCR_URL", "http://127.0.0.1:1224/api/ocr")
UMI_EXE_PATH = os.getenv(
    "UMI_OCR_EXE",
    r"YOUR_UMI_OCR_PATH\Umi-OCR.exe",
)

_parsed = urlparse(UMI_URL)
UMI_HOST = _parsed.hostname or "127.0.0.1"
UMI_PORT = _parsed.port or 1224

mcp = FastMCP("umi-ocr")


# -- 服务保活 ------------------------------------------------
def _port_open(host: str, port: int) -> bool:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(2)
        result = sock.connect_ex((host, port))
        sock.close()
        return result == 0
    except Exception:
        return False


def ensure_umi_service_running(max_wait: int = 30) -> bool:
    if _port_open(UMI_HOST, UMI_PORT):
        return True

    log.info("Umi-OCR 未启动，正在自动拉起...")
    if not os.path.isfile(UMI_EXE_PATH):
        log.error("找不到 Umi-OCR: %s", UMI_EXE_PATH)
        return False

    subprocess.Popen([UMI_EXE_PATH])

    waited = 0.0
    delay = 0.5
    while waited < max_wait:
        time.sleep(delay)
        waited += delay
        if _port_open(UMI_HOST, UMI_PORT):
            log.info("Umi-OCR 就绪（耗时 %.1fs）", waited)
            return True
        delay = min(delay * 2, 8.0)

    log.error("Umi-OCR 启动超时（%ds）", max_wait)
    return False


# -- 文本后处理（轻量规则，纠明显 OCR 瑕疳）------------------
def _clean_ocr(text: str) -> str:
    """肉眼可辨的常见 OCR 用词错误修正，提升 AI 阅读理解"""
    replaces = {
        # 注意: Python3 默认将中文划入 \\w，汉字后接英文没有 \\b 边界
        # 所以英文词用 (?<![a-zA-Z]) 替代 \\b
        r"\bpackspace\b": "backspace",
        r"(?<![a-zA-Z])AMDV(?![a-zA-Z])": "AMD-V",
        r"Windows10(\d{4})": r"Windows 10 \\1",
        r"\bWindows11\b": "Windows 11",
        r"打并": "打开",
        r"重新新": "重新",
        r"选选择": "选择",
        r"设设置": "设置",
    }
    import re as _re
    for pat, repl in replaces.items():
        text = _re.sub(pat, repl, text)
    return text


# -- 核心 OCR 调用 ------------------------------------------------
def _ocr_base64(image_base64: str, is_handwritten: bool = False, confidence_threshold: float = 0.85) -> str:
    """
    封装 Umi-OCR HTTP API 调用，返回处理后的纯文本。
    该函数不负责保活/启动，调用前应先调用 ensure_umi_service_running。
    """
    payload = {
        "base64": image_base64,
        "options": {
            "tbpu.merge_paragraph": True,
        },
    }
    if is_handwritten:
        # Umi-OCR 不一定支持该参数，但保留扩展点，无影响时会被忽略
        payload["options"]["ocr.language"] = "handwritten"

    try:
        res = requests.post(UMI_URL, json=payload, timeout=120)
        res.raise_for_status()
        result = res.json()
    except requests.exceptions.ConnectionError:
        return "Error: 无法连接 Umi-OCR，请确认服务已启动。"
    except requests.exceptions.Timeout:
        return "Error: Umi-OCR 响应超时，图片可能过大。"
    except Exception as e:
        return f"Error: API 请求异常 -- {e}"

    if result.get("code") != 100:
        return f"OCR Error: {result.get('msg', '未知错误')}"

    blocks = result.get("data", [])
    if not blocks:
        return "提示: 图像中未识别到任何文本。"

    valid = [
        b.get("text", "").strip()
        for b in blocks
        if b.get("score", 0.0) > confidence_threshold and len(b.get("text", "").strip()) > 1
    ]
    if not valid:
        return "提示: 识别到的文本置信度过低或内容为空。"

    raw = "\n".join(valid)
    return _clean_ocr(raw)


# -- Tool ----------------------------------------------------
@mcp.tool()
def extract_text_umi_v2(file_path: str, is_handwritten: bool = False) -> str:
    """
    调用 Umi-OCR v2.1.5 提取本地图片文本。
    已内置段落合并与置信度过滤，极致节约 Token。
    专为 AI 阅读理解优化：自动按 Umi-OCR 段落规则分块 + 轻量后处理。

    参数:
        file_path: 图片的绝对本地路径
        is_handwritten: 是否手写笔记（切换手写模型），默认 False
    """
    if not ensure_umi_service_running():
        return "Error: Umi-OCR 服务不可用，无法启动。"

    if not os.path.exists(file_path):
        return f"Error: 文件不存在 {file_path}"
    if not os.path.isfile(file_path):
        return f"Error: 路径不是文件 {file_path}"

    with open(file_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("utf-8")

    return _ocr_base64(b64, is_handwritten)


@mcp.tool()
def ocr_image_base64(image_base64: str, is_handwritten: bool = False) -> str:
    """
    直接从 base64 编码的图片中提取文本。

    节省 token 场景：当图片已经以 base64 形式存在（如粘贴板、
    其他工具返回的图片数据）时，省去写入文件的步骤，
    一步 OCR 到文本。

    参数:
        image_base64: 图片的 base64 编码字符串（含或不含 data URL 前缀均可）
        is_handwritten: 是否手写笔记，默认 False
    """
    if not ensure_umi_service_running():
        return "Error: Umi-OCR 服务不可用，无法启动。"

    # 去掉可能的 data URL 前缀
    if "," in image_base64:
        image_base64 = image_base64.split(",", 1)[1]

    image_base64 = image_base64.strip()
    if not image_base64:
        return "Error: 空的 base64 数据"

    return _ocr_base64(image_base64, is_handwritten)


@mcp.tool()
def ocr_batch(file_paths: List[str], is_handwritten: bool = False) -> str:
    """
    批量 OCR 多张本地图片，一次调用返回所有结果。

    节省 token 场景：需要 OCR 多张图片时，避免多次 MCP 调用的
    往返开销，将多张图片合并为一次调用。

    参数:
        file_paths: 图片的绝对本地路径列表
        is_handwritten: 是否手写笔记，默认 False

    返回:
        按输入顺序返回每张图片的 OCR 结果，用分隔线区隔。
    """
    if not ensure_umi_service_running():
        return "Error: Umi-OCR 服务不可用，无法启动。"

    if not file_paths:
        return "Error: 文件列表为空"

    results = []
    for idx, path in enumerate(file_paths, 1):
        results.append(f"===== 图片 {idx}/{len(file_paths)}: {path} =====")

        if not os.path.exists(path):
            results.append(f"Error: 文件不存在 {path}")
            continue
        if not os.path.isfile(path):
            results.append(f"Error: 路径不是文件 {path}")
            continue

        try:
            with open(path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("utf-8")
            text = _ocr_base64(b64, is_handwritten)
            results.append(text)
        except Exception as e:
            results.append(f"Error: 读取文件异常 -- {e}")

    return "\n\n".join(results)


@mcp.tool()
def check_ocr_status() -> str:
    """
    检查 Umi-OCR 服务是否在运行以及基本状态信息。

    节省 token 场景：在发起重要的 OCR 任务前，先确认服务可用，
    避免在服务未启动时发起多次失败的 OCR 调用。

    返回:
        服务运行状态、监听地址、可执行文件路径等信息。
    """
    is_running = _port_open(UMI_HOST, UMI_PORT)
    exe_exists = os.path.isfile(UMI_EXE_PATH)

    status_lines = [
        f"Umi-OCR 服务状态: {'运行中' if is_running else '未运行'}",
        f"监听地址: {UMI_HOST}:{UMI_PORT}",
        f"API 端点: {UMI_URL}",
        f"可执行文件路径: {UMI_EXE_PATH}",
        f"可执行文件存在: {'是' if exe_exists else '否'}",
    ]

    if not is_running:
        status_lines.append("提示: 服务未运行，调用 OCR 工具时会尝试自动拉起。")

    return "\n".join(status_lines)


# -- 入口 ----------------------------------------------------
@mcp.tool()
def quick_ocr_status() -> str:
    """极简状态检查，仅返回 "running" 或 "stopped"。

    节省 token 场景：替代 check_ocr_status 的完整输出（~200 tokens），
    仅需 ~10 tokens 确认服务状态。适用于高频轮询场景。

    返回:
        "running" 或 "stopped" 或 "error: ..."
    """
    try:
        if _port_open(UMI_HOST, UMI_PORT):
            return "running"
        return "stopped"
    except Exception as e:
        return f"error: {e}"


@mcp.tool()
def ocr_pdf_page(
    pdf_path: str,
    page_number: int = 1,
    is_handwritten: bool = False,
    dpi: int = 200,
    confidence_threshold: float = 0.85,
) -> str:
    """OCR 提取 PDF 指定页文本。

    节省 token 场景：绕过 PDF→截图→存文件→OCR 的多步工作流，
    一步到位。对常见的高考真题 PDF、扫描版教辅尤为高效。

    参数:
        pdf_path: PDF 文件绝对路径
        page_number: 页码（1-based，默认第 1 页）
        is_handwritten: 是否手写笔记，默认 False
        dpi: 渲染分辨率，默认 200（OCR 精度与速度的平衡点）
        confidence_threshold: 置信度阈值，默认 0.85

    返回:
        识别文本或错误信息
    """
    if not ensure_umi_service_running():
        return "Error: Umi-OCR 服务不可用，无法启动。"

    if not os.path.exists(pdf_path):
        return f"Error: 文件不存在 {pdf_path}"

    doc = None
    try:
        doc = fitz.open(pdf_path)
        if page_number < 1 or page_number > len(doc):
            return f"Error: 页码 {page_number} 超出范围（共 {len(doc)} 页）"

        page = doc[page_number - 1]
        mat = fitz.Matrix(dpi / 72, dpi / 72)
        pix = page.get_pixmap(matrix=mat)
        img_bytes = pix.tobytes("png")
        b64 = base64.b64encode(img_bytes).decode("utf-8")
    except fitz.FileDataError:
        return f"Error: 文件不是有效的 PDF 或已损坏 — {pdf_path}"
    except Exception as e:
        return f"Error: PDF 处理异常 — {e}"
    finally:
        if doc is not None:
            doc.close()

    return _ocr_base64(b64, is_handwritten, confidence_threshold)


@mcp.tool()
def ocr_directory(
    directory_path: str,
    extensions: str = "png,jpg,jpeg,bmp,webp",
    recursive: bool = False,
    is_handwritten: bool = False,
    confidence_threshold: float = 0.85,
) -> str:
    """批量 OCR 目录下所有图片。

    节省 token 场景：无需先列出目录再构建文件列表，一步完成
    目录扫描 + 批量 OCR。适合整本扫描版教辅的批量提取。

    参数:
        directory_path: 目录绝对路径
        extensions: 逗号分隔的扩展名（不含点），默认 png,jpg,jpeg,bmp,webp
        recursive: 是否递归子目录，默认 False
        is_handwritten: 是否手写笔记，默认 False
        confidence_threshold: 置信度阈值，默认 0.85

    返回:
        按文件名排序的识别结果，紧凑格式（总数 + 文件名 + 文本）。
    """
    if not ensure_umi_service_running():
        return "Error: Umi-OCR 服务不可用，无法启动。"

    if not os.path.isdir(directory_path):
        return f"Error: 目录不存在 {directory_path}"

    exts = {
        e.strip().lower().lstrip(".")
        for e in extensions.split(",")
        if e.strip()
    }
    if not exts:
        return "Error: 扩展名列表为空"

    # 收集匹配文件
    matched = []
    if recursive:
        for root, dirs, files in os.walk(directory_path):
            for fname in files:
                ext = os.path.splitext(fname)[1].lower().lstrip(".")
                if ext in exts:
                    matched.append(os.path.join(root, fname))
    else:
        try:
            for entry in os.scandir(directory_path):
                if entry.is_file():
                    ext = os.path.splitext(entry.name)[1].lower().lstrip(".")
                    if ext in exts:
                        matched.append(entry.path)
        except PermissionError as e:
            return f"Error: 无权限访问目录 — {e}"

    matched.sort()
    if not matched:
        return f"提示: 目录中未找到匹配的图片文件（扩展名: {extensions}）"

    total = len(matched)
    results = [f"[{total} 张图片]"]

    for idx, path in enumerate(matched, 1):
        try:
            with open(path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("utf-8")
            text = _ocr_base64(b64, is_handwritten, confidence_threshold)
            rel_path = os.path.relpath(path, directory_path)
            results.append(f"[{idx}/{total}] {rel_path}\n{text}")
        except Exception as e:
            rel_path = os.path.relpath(path, directory_path)
            results.append(f"[{idx}/{total}] {rel_path}\nError: {e}")

    return "\n\n".join(results)



@mcp.prompt()
def ocr_workflow_quick() -> str:
    """单张图片快速 OCR 标准流程（固定指令）。
    调用方式: get_prompt("ocr-workflow-quick")
    适用场景: 快速提取单张图片中的文本
    """
    return """# OCR 快速提取流程
## Step 1: 确认服务
调用 quick_ocr_status 确认 Umi-OCR 在线。
## Step 2: 提取文本
调用 extract_text_umi_v2 提取文本：
- 已内置段落合并和置信度过滤（>0.85）
- 如需更多文本（牺牲精度），后续可降低 confidence_threshold
## Step 3: 质量评估
- 文本通顺完整 → 完成
- 文本缺漏较多 → 调低 confidence_threshold 重试（建议 0.60-0.75）
- 疑似手写 → 设置 is_handwritten=true 重试
"""
@mcp.prompt()
def ocr_workflow_pdf() -> str:
    """PDF 逐页 OCR 标准流程（固定指令）。
    调用方式: get_prompt("ocr-workflow-pdf")
    适用场景: PDF 试卷、扫描版教辅的文本提取
    """
    return """# PDF 逐页 OCR 流程
## Step 1: 确认服务
调用 quick_ocr_status 确认 Umi-OCR 在线。
## Step 2: 首页试探
调用 ocr_pdf_page(pdf_path, page_number=1) 试探 OCR 质量。
## Step 3: 调整参数
根据首页结果调整：
- 文字清晰 → 保持默认 dpi=200, confidence_threshold=0.85
- 文字模糊 → 提高 dpi 到 300
- 漏字严重 → 降低 confidence_threshold 到 0.70
- 数学公式/符号过多 → 这是正常现象，OCR 对数学符号识别率有限
## Step 4: 逐页提取
对每一页调用 ocr_pdf_page(pdf_path, page_number=N)。
建议每次提取后附加简短标记如 "[P3]" 以便后续定位。
"""
@mcp.prompt()
def ocr_workflow_batch() -> str:
    """整本教辅/试卷批量 OCR 标准流程（固定指令）。
    调用方式: get_prompt("ocr-workflow-batch")
    适用场景: 整本扫描教材、多页试卷的批量提取
    """
    return """# 批量 OCR 提取流程
## Step 1: 确认服务
调用 quick_ocr_status 确认 Umi-OCR 在线。
## Step 2: 目录扫描
调用 ocr_directory(directory_path, recursive=true) 一次性扫描所有图片。
## Step 3: 质量抽样
随机抽查 2-3 个结果，判断整体 OCR 质量。
## Step 4: 失败重试
对于返回 "提示:" 或 "Error:" 的结果，单独调用 extract_text_umi_v2 重试：
- 降低 confidence_threshold 到 0.60-0.75
- 如有手写内容，设置 is_handwritten=true
## Step 5: 结果整理
将提取的文本按原始文件名顺序拼接为完整文档。
"""
if __name__ == "__main__":
    mcp.run(transport="stdio")
