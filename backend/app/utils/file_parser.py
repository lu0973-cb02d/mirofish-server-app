"""
文件解析工具
支持PDF、Markdown、TXT文件的文本提取
"""

import re
from pathlib import Path
from typing import List

from .errors import Explained


class UnreadableFile(Explained):
    """文件读不了。消息说明原因，可以直接给用户看"""


def _read_text_with_fallback(file_path: str) -> str:
    """
    读取文本文件，UTF-8失败时自动探测编码。
    
    采用多级回退策略：
    1. 首先尝试 UTF-8 解码
    2. 使用 charset_normalizer 检测编码
    3. 回退到 chardet 检测编码
    4. 最终使用 UTF-8 + errors='replace' 兜底
    
    Args:
        file_path: 文件路径
        
    Returns:
        解码后的文本内容
    """
    data = Path(file_path).read_bytes()
    
    # 首先尝试 UTF-8
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        pass
    
    # 尝试使用 charset_normalizer 检测编码
    encoding = None
    try:
        from charset_normalizer import from_bytes
        best = from_bytes(data).best()
        if best and best.encoding:
            encoding = best.encoding
    except Exception:
        pass
    
    # 回退到 chardet
    if not encoding:
        try:
            import chardet
            result = chardet.detect(data)
            encoding = result.get('encoding') if result else None
        except Exception:
            pass
    
    # 最终兜底：使用 UTF-8 + replace
    if not encoding:
        encoding = 'utf-8'
    
    return data.decode(encoding, errors='replace')


class FileParser:
    """文件解析器"""
    
    SUPPORTED_EXTENSIONS = {'.pdf', '.md', '.markdown', '.txt'}
    
    @classmethod
    def extract_text(cls, file_path: str) -> str:
        """取出文件里的文字。读不了、或者里面没有文字时抛 UnreadableFile"""
        suffix = Path(file_path).suffix.lower()
        if suffix not in cls.SUPPORTED_EXTENSIONS:
            raise UnreadableFile("不支持这种格式，请用 PDF、Markdown 或 TXT 文件。")
        if suffix == '.pdf':
            return cls._extract_from_pdf(file_path)
        text = _read_text_with_fallback(file_path)
        if not text.strip():
            raise UnreadableFile("文件是空的。")
        return text
    
    @staticmethod
    def _extract_from_pdf(file_path: str) -> str:
        """从PDF提取文本"""
        import fitz  # PyMuPDF，导入较慢，用到时才导入
        
        try:
            with fitz.open(file_path) as doc:
                if doc.needs_pass:
                    raise UnreadableFile("文件有密码，请去掉密码后再上传。")
                pages = [page.get_text() for page in doc]
        except fitz.EmptyFileError as error:
            raise UnreadableFile("文件是空的。") from error
        except (fitz.FileDataError, RuntimeError, ValueError) as error:
            raise UnreadableFile("文件打不开，可能已经损坏。") from error
        text = "\n\n".join(page for page in pages if page.strip())
        # 扫描件每页只是一张图，最多能取出页码之类的零星字符
        if len(re.sub(r"\s", "", text)) < max(30, 10 * len(pages)):
            raise UnreadableFile("里面几乎没有文字，多半是扫描件。请先做文字识别（OCR）再上传。")
        return text


def split_text_into_chunks(
    text: str, 
    chunk_size: int = 500, 
    overlap: int = 50
) -> List[str]:
    """
    将文本分割成小块
    
    Args:
        text: 原始文本
        chunk_size: 每块的字符数
        overlap: 重叠字符数
        
    Returns:
        文本块列表
    """
    if len(text) <= chunk_size:
        return [text] if text.strip() else []
    
    chunks = []
    start = 0
    
    while start < len(text):
        end = start + chunk_size
        
        # 尝试在句子边界处分割
        if end < len(text):
            # 查找最近的句子结束符
            for sep in ['。', '！', '？', '.\n', '!\n', '?\n', '\n\n', '. ', '! ', '? ']:
                last_sep = text[start:end].rfind(sep)
                # 断点落在重叠部分里的话，下一块又从原处开始，永远切不完
                if last_sep > max(chunk_size * 0.3, overlap):
                    end = start + last_sep + len(sep)
                    break
        
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        
        # 下一个块从重叠位置开始
        start = end - overlap if end < len(text) else len(text)
    
    return chunks

