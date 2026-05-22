"""
Boss直聘 薪资字体反爬解码模块

Boss直聘使用自定义 WebFont (.woff2) 将薪资数字映射为 PUA (Private Use Area) Unicode 字符，
导致 element.text 获取到的是乱码（如 \ue039\ue03a 而非 "89"）。

本模块通过以下方式解决：
1. 从页面 <style> 标签或 @font-face 中提取字体文件 URL
2. 下载并解析 .woff2 字体文件（用 fontTools）
3. 对比标准字形，建立 PUA 字符 -> 实际数字 的映射表
4. 提供解码函数，将乱码薪资文本还原为明文
"""
import hashlib
import logging
import os
import re
import time
from io import BytesIO
from pathlib import Path
from typing import Optional

import requests

from fontTools.ttLib import TTFont

_log = logging.getLogger("boss")


class SalaryFontDecoder:
    """Boss直聘 薪资字体解码器"""

    # 标准数字的 Unicode 码点
    DIGIT_UNICODES = set(ord(c) for c in "0123456789")

    # PUA 范围 (Private Use Area): U+E000–U+F8FF
    PUA_RANGE = (0xE000, 0xF8FF)

    def __init__(self, font_cache_dir: Optional[str] = None):
        self._mapping: Optional[dict] = None  # int(char_code) -> str(digit)
        self._font_hash: Optional[str] = None
        if font_cache_dir:
            self._cache_dir = Path(font_cache_dir)
        else:
            self._cache_dir = Path(__file__).parent / "data" / "font_cache"
        self._cache_dir.mkdir(parents=True, exist_ok=True)

    def _download_font(self, font_url: str) -> bytes:
        """下载字体文件，带重试和缓存"""
        # 用 URL hash 作为缓存文件名
        url_hash = hashlib.md5(font_url.encode()).hexdigest()[:12]
        ext = ".woff2" if ".woff2" in font_url else ".ttf"
        cache_file = self._cache_dir / f"{url_hash}{ext}"

        if cache_file.exists():
            _log.debug(f"字体缓存命中: {cache_file}")
            return cache_file.read_bytes()

        _log.info(f"下载Boss直聘字体: {font_url[:80]}...")
        for attempt in range(3):
            try:
                resp = requests.get(font_url, timeout=15,
                                    headers={
                                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                                        "Referer": "https://www.zhipin.com/",
                                    })
                resp.raise_for_status()
                data = resp.content
                cache_file.write_bytes(data)
                _log.info(f"字体下载完成: {len(data)} bytes")
                return data
            except Exception as e:
                _log.warning(f"字体下载失败 (attempt {attempt+1}): {e}")
                time.sleep(2)

        raise RuntimeError(f"字体下载失败: {font_url}")

    def _parse_font_mapping(self, font_data: bytes) -> dict:
        """
        解析字体文件，建立 PUA 字符 -> 数字 的映射。

        原理: Boss直聘的自定义字体中，数字 0-9 被映射到了 PUA 码位。
        字体中包含两组字形：标准数字字形（用于参考）和 PUA 映射字形。
        我们通过字形轮廓对比来确定 PUA 字符对应的实际数字。
        """
        font = TTFont(BytesIO(font_data))
        cmap = font.getBestCmap()

        # 收集所有字形名称及其轮廓
        glyph_sets = font.getGlyphSet()

        # 策略1: 通过字形名称推断
        # Boss直聘的字体有时会用有意义的字形名称
        mapping = {}
        pua_entries = []

        for codepoint, glyph_name in cmap.items():
            if self.PUA_RANGE[0] <= codepoint <= self.PUA_RANGE[1]:
                pua_entries.append((codepoint, glyph_name))
            elif codepoint in self.DIGIT_UNICODES:
                # 标准数字在自定义字体中的字形
                pass

        # 策略2: 通过字形轮廓哈希对比
        # 获取标准数字 0-9 的字形轮廓哈希
        digit_hashes = {}
        for digit_char in "0123456789":
            digit_code = ord(digit_char)
            if digit_code in cmap:
                glyph_name = cmap[digit_code]
                try:
                    g = glyph_sets[glyph_name]
                    # 用字形绘制后的坐标点来生成哈希
                    h = self._glyph_hash(g)
                    digit_hashes[digit_char] = h
                except Exception:
                    pass

        # 对 PUA 字符，计算轮廓哈希并与标准数字对比
        if digit_hashes:
            for codepoint, glyph_name in pua_entries:
                try:
                    g = glyph_sets[glyph_name]
                    h = self._glyph_hash(g)
                    for digit_char, d_hash in digit_hashes.items():
                        if h == d_hash:
                            mapping[codepoint] = digit_char
                            break
                except Exception:
                    continue

        # 策略3: 如果轮廓对比失败，尝试通过 cmap 排序推断
        # Boss直聘的字体通常按固定顺序映射：PUA码位从小到大对应 0-9
        if not mapping and len(pua_entries) >= 10:
            # 按 codepoint 排序，假设前10个 PUA 字符对应 0-9
            sorted_pua = sorted(pua_entries, key=lambda x: x[0])
            for i, (codepoint, glyph_name) in enumerate(sorted_pua[:10]):
                mapping[codepoint] = str(i)

        font.close()
        return mapping

    @staticmethod
    def _glyph_hash(glyph) -> str:
        """生成字形轮廓的哈希值用于对比"""
        try:
            from fontTools.pens.recordingPen import RecordingPen
            pen = RecordingPen()
            glyph.draw(pen)
            # 将操作序列转换为可哈希的字符串
            ops = []
            for op, args in pen.value:
                # 四舍五入坐标以消除微小差异
                rounded = tuple(round(x, 1) if isinstance(x, float) else x for x in args)
                ops.append(f"{op}{rounded}")
            return hashlib.md5("|".join(ops).encode()).hexdigest()
        except Exception:
            return ""

    def _extract_font_url_from_page(self, page) -> Optional[str]:
        """
        从页面中提取 Boss直聘薪资字体 URL。

        方法1: JS 扫描所有 @font-face（CSS Rules + document.fonts）
        方法2: 从页面完整 HTML/CSS 源码中正则匹配
        方法3: 扫描 <link rel=stylesheet> 外链 CSS 内容
        方法4: DrissionPage listen 捕获网络请求中的字体URL
        """
        # ── 方法1: JS 扫描 document.fonts (FontFaceSet) ──────────────────────
        try:
            js_code = """
            (() => {
                const results = [];
                // 方法1a: StyleSheets API
                for (const sheet of document.styleSheets) {
                    try {
                        for (const rule of sheet.cssRules || []) {
                            if (rule.type === CSSRule.FONT_FACE_RULE) {
                                const fontFamily = rule.style.getPropertyValue('font-family') || '';
                                const src = rule.style.getPropertyValue('src') || '';
                                if (src && src.includes('woff')) {
                                    results.push({ fontFamily, src });
                                }
                            }
                        }
                    } catch (e) {}
                }
                // 方法1b: document.fonts
                try {
                    for (const ff of document.fonts) {
                        if (ff.status === 'loaded' || ff.status === 'loading') {
                            results.push({ fontFamily: ff.family, src: '' });
                        }
                    }
                } catch(e) {}
                return results;
            })()
            """
            font_faces = page.run_js(js_code)
            _log.debug(f"JS font_faces 结果: {font_faces}")
            if font_faces:
                for ff in font_faces:
                    src = ff.get("src", "") or ""
                    family = ff.get("fontFamily", "") or ""
                    # 优先匹配 kanzhun 相关字体
                    if "kanzhun" in family.lower() or "kanzhun" in src.lower():
                        url_match = re.search(r'url\(["\']?(https?://[^"\')\s]+\.woff2?)["\']?\)', src)
                        if url_match:
                            _log.info(f"方法1a 找到 kanzhun 字体: {url_match.group(1)[:80]}")
                            return url_match.group(1)
                # 没有 kanzhun，返回第一个 woff2 URL
                for ff in font_faces:
                    src = ff.get("src", "") or ""
                    url_match = re.search(r'url\(["\']?(https?://[^"\')\s]+\.woff2?)["\']?\)', src)
                    if url_match:
                        _log.info(f"方法1b 找到 woff2 字体: {url_match.group(1)[:80]}")
                        return url_match.group(1)
        except Exception as e:
            _log.warning(f"JS 提取字体 URL 失败: {e}")

        # ── 方法2: 从完整 HTML 源码中扫描所有 woff2 URL ─────────────────────
        try:
            html = page.html
            # 扫描所有 woff2 链接（包括相对路径和 CDN 绝对路径）
            all_woff2 = re.findall(
                r'url\(["\']?((?:https?://|//)[^"\')\s]+\.woff2?[^"\')\s]*)["\']?\)',
                html, re.IGNORECASE
            )
            _log.debug(f"HTML中找到 {len(all_woff2)} 个 woff2 URL")
            for u in all_woff2:
                if "kanzhun" in u.lower() or "font" in u.lower() or "zpfont" in u.lower():
                    if u.startswith("//"):
                        u = "https:" + u
                    _log.info(f"方法2 找到字体 URL: {u[:80]}")
                    return u
            # 没有优先匹配，返回第一个
            if all_woff2:
                u = all_woff2[0]
                if u.startswith("//"):
                    u = "https:" + u
                _log.info(f"方法2 兜底返回第一个 woff2 URL: {u[:80]}")
                return u
        except Exception as e:
            _log.warning(f"HTML 正则提取字体 URL 失败: {e}")

        # ── 方法3: 从页面所有 <style> 标签中扫描 ────────────────────────────
        try:
            styles_js = """
            (() => {
                const texts = [];
                document.querySelectorAll('style').forEach(s => texts.push(s.textContent || ''));
                return texts.join('\\n');
            })()
            """
            style_text = page.run_js(styles_js) or ""
            all_woff2 = re.findall(
                r'url\(["\']?((?:https?://|//)[^"\')\s]+\.woff2?[^"\')\s]*)["\']?\)',
                style_text, re.IGNORECASE
            )
            if all_woff2:
                u = all_woff2[0]
                if u.startswith("//"):
                    u = "https:" + u
                _log.info(f"方法3 从 <style> 找到字体 URL: {u[:80]}")
                return u
        except Exception as e:
            _log.warning(f"style标签扫描失败: {e}")

        # ── 方法4: 尝试从 performance.getEntriesByType 拿字体请求 ────────────
        try:
            perf_js = """
            (() => {
                const entries = performance.getEntriesByType('resource');
                const fonts = entries.filter(e =>
                    e.initiatorType === 'css' || e.name.includes('.woff')
                ).map(e => e.name);
                return fonts;
            })()
            """
            font_urls = page.run_js(perf_js) or []
            _log.debug(f"performance API 找到 {len(font_urls)} 个资源")
            for u in font_urls:
                if ".woff" in u.lower():
                    _log.info(f"方法4 performance API 找到字体: {u[:80]}")
                    return u
        except Exception as e:
            _log.warning(f"performance API 提取失败: {e}")

        _log.warning("所有方法均未找到 Boss直聘 薪资字体 URL")
        return None

    def build_mapping(self, page) -> dict:
        """
        从浏览器页面中提取字体并建立字符映射。

        返回: {int(codepoint): str(digit)} 映射表
        """
        font_url = self._extract_font_url_from_page(page)
        if not font_url:
            _log.warning("未找到 Boss直聘 薪资字体 URL，无法解码薪资")
            return {}

        # 检查是否已缓存相同字体的映射
        url_hash = hashlib.md5(font_url.encode()).hexdigest()[:12]
        mapping_cache = self._cache_dir / f"mapping_{url_hash}.json"

        if mapping_cache.exists():
            import json
            with open(mapping_cache, "r", encoding="utf-8") as f:
                cached = json.load(f)
            # 将字符串 key 转回 int
            self._mapping = {int(k): v for k, v in cached.items()}
            self._font_hash = url_hash
            _log.info(f"字体映射缓存命中: {mapping_cache}")
            return self._mapping

        try:
            font_data = self._download_font(font_url)
            self._mapping = self._parse_font_mapping(font_data)
            self._font_hash = url_hash

            if self._mapping:
                # 缓存映射表
                import json
                with open(mapping_cache, "w", encoding="utf-8") as f:
                    json.dump({str(k): v for k, v in self._mapping.items()}, f, indent=2)
                _log.info(f"字体映射建立完成: {len(self._mapping)} 个字符, 已缓存到 {mapping_cache}")

            return self._mapping or {}
        except Exception as e:
            _log.error(f"字体解析失败: {e}")
            return {}

    def decode(self, text: str) -> str:
        """
        解码 Boss直聘 薪资字符串。

        将 PUA 字符替换为对应的实际数字。
        如果映射表未建立或字符不在映射中，原样返回。

        示例:
            decode("\\ue039\\ue03a-\\ue035\\ue031K") -> "89-40K"
        """
        if not self._mapping:
            return text

        result = []
        for char in text:
            code = ord(char)
            if code in self._mapping:
                result.append(self._mapping[code])
            else:
                result.append(char)

        decoded = "".join(result)
        if decoded != text:
            _log.debug(f"薪资解码: '{text}' -> '{decoded}'")
        return decoded


# 全局单例（延迟初始化）
_decoder: Optional[SalaryFontDecoder] = None


def get_decoder() -> SalaryFontDecoder:
    global _decoder
    if _decoder is None:
        _decoder = SalaryFontDecoder()
    return _decoder


def init_decoder(page, font_cache_dir: Optional[str] = None) -> SalaryFontDecoder:
    """
    初始化解码器并从页面构建字体映射。
    应在搜索开始前调用一次。
    """
    global _decoder
    _decoder = SalaryFontDecoder(font_cache_dir=font_cache_dir)
    _decoder.build_mapping(page)
    return _decoder


def decode_salary(text: str) -> str:
    """便捷函数：解码薪资字符串"""
    if _decoder is None:
        return text
    return _decoder.decode(text)
