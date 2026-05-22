"""
字体解码器诊断脚本

用法（在Boss直聘搜索结果页面打开的情况下运行）：
  python debug_font.py

会输出：
- 找到的字体URL
- 字体中的字形数量
- PUA 字符映射表
- 解码测试
"""
import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

from DrissionPage import ChromiumPage, ChromiumOptions

def main():
    print("=== Boss直聘字体解码器诊断 ===\n")

    # 连接到已有的 Chrome 实例（debug port 9222）
    opts = ChromiumOptions()
    opts.set_argument("--remote-debugging-port", "9222")
    try:
        page = ChromiumPage(addr_or_opts=opts)
    except Exception as e:
        print(f"无法连接 Chrome（需要在 Chrome 已打开 Boss直聘搜索页的情况下运行）: {e}")
        return

    print(f"当前页面URL: {page.url}")

    # 1. 诊断：输出所有 @font-face 信息
    print("\n--- 所有 @font-face CSS Rules ---")
    js_debug = """
    (() => {
        const results = [];
        for (const sheet of document.styleSheets) {
            try {
                for (const rule of sheet.cssRules || []) {
                    if (rule.type === CSSRule.FONT_FACE_RULE) {
                        results.push({
                            family: rule.style.getPropertyValue('font-family'),
                            src: rule.style.getPropertyValue('src'),
                            weight: rule.style.getPropertyValue('font-weight'),
                        });
                    }
                }
            } catch (e) {
                results.push({ error: e.toString(), href: sheet.href || '' });
            }
        }
        return results;
    })()
    """
    faces = page.run_js(js_debug) or []
    if not faces:
        print("  未找到任何 @font-face 规则（可能 CSS 已加载在 Shadow DOM 或 cross-origin）")
    for i, ff in enumerate(faces):
        print(f"  [{i}] family={ff.get('family','?')} src={ff.get('src','?')[:100]}")

    # 2. 诊断：performance.getEntriesByType
    print("\n--- performance.getEntries (type=resource, woff) ---")
    perf_js = """
    (() => {
        const entries = performance.getEntriesByType('resource');
        return entries
            .filter(e => e.name.includes('.woff') || e.name.includes('font'))
            .map(e => ({ name: e.name, type: e.initiatorType }));
    })()
    """
    res_entries = page.run_js(perf_js) or []
    if not res_entries:
        print("  performance API 没有找到字体资源（可能是 same-origin 限制或字体未加载）")
    for e in res_entries:
        print(f"  {e.get('type','?')} - {e.get('name','?')[:100]}")

    # 3. 用 font_decoder 实际跑一遍
    print("\n--- 调用 font_decoder.init_decoder() ---")
    from font_decoder import SalaryFontDecoder
    decoder = SalaryFontDecoder()
    mapping = decoder.build_mapping(page)
    if mapping:
        print(f"  ✅ 映射建立成功！共 {len(mapping)} 个字符")
        for code, digit in sorted(mapping.items()):
            print(f"    U+{code:04X} -> '{digit}'")
    else:
        print("  ❌ 映射建立失败")

    # 4. 手动测试解码（如果有乱码薪资可以粘贴到这里）
    test_texts = [
        "\ue039\ue03a-\ue035\ue031K",   # 示例PUA字符
    ]
    if mapping:
        print("\n--- 解码测试 ---")
        for t in test_texts:
            decoded = decoder.decode(t)
            print(f"  '{t}' -> '{decoded}'")

    print("\n=== 诊断完毕 ===")


if __name__ == "__main__":
    main()
