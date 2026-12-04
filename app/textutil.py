"""文本归一化、bigram 切分、FTS 查询构造、命中片段。"""
import re
import unicodedata

WS = re.compile(r"[\s\u3000\u00a0]+")
CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
ASCII_WORD = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*")
CN_PUNCT = "，。、；：？！（）《》【】“”‘’…—～·"

# 归一化时的全角→半角映射（仅用于生成索引，不改原文）
_FW = {ord(c): ord(c) - 0xFEE0 for c in
       "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
       "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ"}


def collapse(text: str):
    """去掉所有空白，返回 (折叠文本, 折叠下标→原下标 的列表)。

    命中搜索在折叠文本上做，避免关键词被换行/空格截断；
    再借 idxmap 映射回原文偏移，PDF 才能对上字符框。
    """
    out = []
    idxmap = []
    for i, ch in enumerate(text):
        if ch.isspace() or ch == "\u3000" or ch == "\u00a0":
            continue
        out.append(ch)
        idxmap.append(i)
    return "".join(out), idxmap


def normalize_for_index(text: str) -> str:
    """生成 bigram 用的归一化文本：去空白、全角转半角、统一小写。"""
    t = unicodedata.normalize("NFKC", text)
    t = WS.sub("", t)
    return t.lower()


def bigrams(s: str):
    if len(s) < 2:
        return [s] if s else []
    return [s[i:i + 2] for i in range(len(s) - 1)]


def make_body(text: str) -> str:
    """把一页/一段文本转成 FTS5 的 body（bigram 空格串）。"""
    t = normalize_for_index(text)
    return " ".join(bigrams(t))


def split_query(q: str):
    """把查询拆成 中文连续段 与 英文/数字词。"""
    cjk_parts = CJK.findall(q)
    ascii_parts = [w for w in ASCII_WORD.findall(q) if not CJK.search(w)]
    return cjk_parts, ascii_parts


def build_fts_query(q: str):
    """构造 FTS5 MATCH 表达式。

    返回 (expr, fallback_like)：
      expr 为 None 表示无法用 FTS（例如只有一个汉字），需退回 LIKE。
    """
    q = q.replace('"', " ").strip()
    if not q:
        return None, True

    cjk_parts, ascii_parts = split_query(q)
    parts = []
    needs_like = False

    for cp in cjk_parts:
        b = bigrams(normalize_for_index(cp))
        if len(b) >= 1 and len(normalize_for_index(cp)) >= 2:
            parts.append('"' + " ".join(b) + '"')
        else:
            needs_like = True

    for w in ascii_parts:
        w = w.strip("._-")
        if len(w) >= 2:
            parts.append('"' + w + '"')

    if needs_like or not parts:
        return None, True

    return " AND ".join(parts), False


def make_snippet(text: str, start: int, end: int, radius: int = 42):
    """返回命中前后片段（不含 HTML，前端自行高亮，避免注入）。"""
    s = max(0, start - radius)
    e = min(len(text), end + radius)
    before = text[s:start]
    match = text[start:end]
    after = text[end:e]
    # 片段内部仍可能带换行，压成单行更易读
    clean = lambda x: WS.sub(" ", x)
    return {
        "before": ("…" if s > 0 else "") + clean(before),
        "match": clean(match),
        "after": clean(after) + ("…" if e < len(text) else ""),
    }
