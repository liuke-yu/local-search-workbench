"""检索：FTS5 召回 → 原文精查 → 片段与锚点。"""
from __future__ import annotations

import difflib
import time

from .db import connect
from .textutil import bigrams, build_fts_query, collapse, make_snippet, normalize_for_index

MAX_UNITS_PER_FILE = 3
CANDIDATE_CAP = 4000
FUZZY_CAP = 80
FUZZY_RATIO = 0.68


def _relaxed_exprs(q: str):
    """把查询拆成"少一个 bigram"的若干变体。

    OCR 只要错一个字，严格短语查询就整词失配。放宽一格后仍能召回，
    再由精确/相似度比对给出真实命中位置，比直接给"搜不到"有用得多。
    """
    bg = bigrams(normalize_for_index(q))
    if len(bg) < 3:
        return []
    return ['"' + " ".join(bg[:i] + bg[i + 1:]) + '"' for i in range(len(bg))]


def _find_all(text: str, q: str, limit: int = 3):
    """在原文中定位全部命中，返回 [(start, end)]。关键词可能被换行截断，
    所以在去空白的折叠文本上找，再映射回原文下标。"""
    if not text or not q:
        return []
    folded, idxmap = collapse(text)
    needle, _ = collapse(q)
    if not needle:
        return []
    out = []
    start = 0
    low_folded, low_needle = folded.lower(), needle.lower()
    while len(out) < limit:
        p = low_folded.find(low_needle, start)
        if p < 0:
            break
        s_orig = idxmap[p]
        e_orig = idxmap[p + len(needle) - 1] + 1
        out.append((s_orig, e_orig))
        start = p + len(needle)
    return out


def _fuzzy_windows(text: str, needle: str, limit: int = 2):
    """在文本中做容错查找（允许 OCR 错字），返回 [(start, end, ratio)]。

    只在"查询里的某个相邻字对真的出现过"的位置做相似度比较。
    早期版本对整页逐字滑窗，一页要做几千次 SequenceMatcher，
    查询直接慢到 1 秒；改成按字对定位后只比几十个位置。
    """
    if not text or not needle or len(needle) < 2:
        return []
    n = len(needle)
    bg = bigrams(needle)

    cand = set()
    for b in bg:
        start = 0
        while True:
            i = text.find(b, start)
            if i < 0:
                break
            for off in range(-2, 3):
                p = i + off
                if 0 <= p <= max(0, len(text) - n + 2):
                    cand.add(p)
            start = i + len(b)
    if not cand:
        return []

    sm = difflib.SequenceMatcher(None)
    sm.set_seq2(needle)
    best = []
    for p in cand:
        for width in (n, n - 1, n + 1, n - 2, n + 2):
            if width < 2 or p + width > len(text):
                continue
            seg = text[p:p + width]
            sm.set_seq1(seg)
            if sm.real_quick_ratio() < FUZZY_RATIO or sm.quick_ratio() < FUZZY_RATIO:
                continue
            r = sm.ratio()
            if r >= FUZZY_RATIO:
                best.append((p, p + width, r))
    if not best:
        return []
    best.sort(key=lambda x: -x[2])
    out, used = [], []
    for (s, e, r) in best:
        if any(not (e <= s2 or s >= e2) for (s2, e2) in used):
            continue
        out.append((s, e, r))
        used.append((s, e))
        if len(out) >= limit:
            break
    return out


def fuzzy_search_ocr(q: str, root_id: int | None = None, limit: int = 10):
    """对 OCR 文本做容错检索：识别错字时整词匹配会失效，这里按相似度兜一层。"""
    nq = normalize_for_index(q)
    bg = bigrams(nq)
    if len(bg) < 2:
        return []

    conn = connect()
    expr = " OR ".join('"' + b + '"' for b in bg)
    sql = ("SELECT u.id AS unit_id, u.file_id, u.no, u.label, u.text,"
           "       bm25(units_fts) AS rank "
           "FROM units_fts JOIN units u ON u.id = units_fts.rowid "
           "JOIN files f ON f.id = u.file_id "
           "WHERE units_fts MATCH ? AND f.doc_kind='scanned_ocr' ")
    params = [expr]
    if root_id:
        sql += "AND f.root_id=? "
        params.append(root_id)
    sql += "ORDER BY rank LIMIT ?"
    params.append(FUZZY_CAP)

    try:
        rows = conn.execute(sql, params).fetchall()
    except Exception:
        return []

    results = {}
    for r in rows:
        text = r["text"] or ""
        wins = _fuzzy_windows(text, nq, limit=1)
        if not wins:
            continue
        s, e, ratio = wins[0]
        if ratio < FUZZY_RATIO:
            continue
        fid = r["file_id"]
        if fid in results:
            continue
        f = conn.execute(
            "SELECT f.*, r.label AS root_label FROM files f JOIN roots r ON r.id=f.root_id WHERE f.id=?",
            (fid,)).fetchone()
        if not f:
            continue
        snip = make_snippet(text, s, e)
        snip["approx"] = True
        results[fid] = {
            "file_id": fid,
            "name": f["name"],
            "rel_path": f["rel_path"],
            "ext": f["ext"],
            "doc_kind": f["doc_kind"],
            "pages": f["pages"],
            "chars": f["chars"],
            "root_id": f["root_id"],
            "root_label": f["root_label"],
            "match_kind": "ocr_fuzzy",
            "score": round(ratio, 2),
            "hits": [{
                "unit_id": r["unit_id"], "kind": "page", "no": r["no"],
                "label": r["label"], "count": 1, "snippet": snip,
            }],
            "hit_count": 1,
        }
        if len(results) >= limit:
            break
    return list(results.values())


def search(q: str, root_id: int | None = None, ext_filter: str | None = None,
           limit: int = 30, offset: int = 0):
    t0 = time.time()
    q = (q or "").strip()
    if not q:
        return {"total": 0, "took_ms": 0, "items": [], "mode": "empty"}

    conn = connect()
    expr, need_like = build_fts_query(q)
    mode = "fts"

    # ---- 1. 内容召回
    cand = []
    if expr:
        sql = (
            "SELECT u.id AS unit_id, u.file_id, u.kind, u.no, u.label,"
            "       bm25(units_fts) AS rank "
            "FROM units_fts JOIN units u ON u.id = units_fts.rowid "
            "WHERE units_fts MATCH ? "
        )
        params = [expr]
        if root_id:
            sql = sql.replace(
                "WHERE units_fts MATCH ? ",
                "WHERE units_fts MATCH ? AND u.file_id IN (SELECT id FROM files WHERE root_id=?) ")
            params.append(root_id)
        sql += "ORDER BY rank LIMIT ?"
        params.append(CANDIDATE_CAP)
        try:
            cand = conn.execute(sql, params).fetchall()
        except Exception:
            cand = []
            need_like = True

    # ---- 2. 严格查询无结果时，放宽一个 bigram 再试（OCR 错字兜底）
    if expr and not cand:
        relaxed = _relaxed_exprs(q)
        if relaxed:
            mode = "relaxed"
            seen_units = set()
            for expr2 in relaxed:
                sql2 = (
                    "SELECT u.id AS unit_id, u.file_id, u.kind, u.no, u.label,"
                    "       bm25(units_fts) AS rank "
                    "FROM units_fts JOIN units u ON u.id = units_fts.rowid "
                    "WHERE units_fts MATCH ? "
                )
                params2 = [expr2]
                if root_id:
                    sql2 = sql2.replace(
                        "WHERE units_fts MATCH ? ",
                        "WHERE units_fts MATCH ? AND u.file_id IN "
                        "(SELECT id FROM files WHERE root_id=?) ")
                    params2.append(root_id)
                sql2 += "ORDER BY rank LIMIT 200"
                try:
                    for r in conn.execute(sql2, params2):
                        if r["unit_id"] in seen_units:
                            continue
                        seen_units.add(r["unit_id"])
                        cand.append(r)
                except Exception:
                    continue
                if len(cand) >= CANDIDATE_CAP // 4:
                    break

    # ---- 2b. 短词回退：单汉字或 FTS 不可用时用 LIKE 扫（限根内）
    if need_like and not cand:
        mode = "like"
        like = f"%{q}%"
        sql = "SELECT id AS unit_id, file_id, kind, no, label, 0 AS rank FROM units WHERE text LIKE ?"
        params = [like]
        if root_id:
            sql += " AND file_id IN (SELECT id FROM files WHERE root_id=?)"
            params.append(root_id)
        sql += " LIMIT ?"
        params.append(CANDIDATE_CAP)
        cand = conn.execute(sql, params).fetchall()

    # ---- 3. 文件名命中
    fsql = ("SELECT id, rel_path, name, ext, doc_kind, pages, chars, error FROM files "
            "WHERE name LIKE ?")
    fparams = [f"%{q}%"]
    if root_id:
        fsql += " AND root_id=?"
        fparams.append(root_id)
    if ext_filter:
        exts = [e.strip().lower().lstrip(".") for e in ext_filter.split(",") if e.strip()]
        if exts:
            fsql += " AND ext IN (" + ",".join("?" * len(exts)) + ")"
            fparams.extend(["." + e for e in exts])
    fsql += " ORDER BY size DESC LIMIT 200"
    name_rows = conn.execute(fsql, fparams).fetchall()

    # ---- 4. 内容候选按文件聚合
    order = []
    grouped: dict[int, list] = {}
    for r in cand:
        fid = r["file_id"]
        if fid not in grouped:
            grouped[fid] = []
            order.append(fid)
        if len(grouped[fid]) < MAX_UNITS_PER_FILE:
            grouped[fid].append(r)

    items = []
    for fid in order:
        f = conn.execute(
            "SELECT f.*, r.label AS root_label FROM files f JOIN roots r ON r.id=f.root_id WHERE f.id=?",
            (fid,)).fetchone()
        if not f:
            continue
        if ext_filter:
            exts = {("." + e.strip().lower().lstrip(".")) for e in ext_filter.split(",") if e.strip()}
            if exts and f["ext"] not in exts:
                continue
        hits = []
        for r in grouped[fid]:
            u = conn.execute("SELECT text FROM units WHERE id=?", (r["unit_id"],)).fetchone()
            text = u["text"] if u else ""
            positions = _find_all(text, q, limit=50)
            approx = False
            if not positions:
                # 严格找不到（多半是 OCR 错字），用相似窗口给出大致位置
                fw = _fuzzy_windows(text, q, limit=1)
                if fw:
                    s, e, _ratio = fw[0]
                    positions = [(s, e)]
                    approx = True
            if not positions:
                positions = [(0, 0)]
            s, e = positions[0]
            hits.append({
                "unit_id": r["unit_id"],
                "kind": r["kind"],
                "no": r["no"],
                "label": r["label"],
                "count": len(positions),
                "approx": approx,
                "snippet": make_snippet(text, s, e),
            })
        items.append({
            "file_id": fid,
            "name": f["name"],
            "rel_path": f["rel_path"],
            "ext": f["ext"],
            "doc_kind": f["doc_kind"],
            "pages": f["pages"],
            "chars": f["chars"],
            "root_id": f["root_id"],
            "root_label": f["root_label"],
            "match_kind": "content",
            "hits": hits,
            "hit_count": len(hits),
        })

    # ---- 5. 仅文件名命中的
    seen = {i["file_id"] for i in items}
    for f in name_rows:
        if f["id"] in seen:
            continue
        items.append({
            "file_id": f["id"],
            "name": f["name"],
            "rel_path": f["rel_path"],
            "ext": f["ext"],
            "doc_kind": f["doc_kind"],
            "pages": f["pages"],
            "chars": f["chars"],
            "root_id": root_id,
            "root_label": "",
            "match_kind": "filename",
            "hits": [],
            "hit_count": 0,
        })

    # ---- 6. OCR 文本的容错补充（识别错字导致整词搜不到时兜底）
    if len(q) >= 2:
        try:
            extra = fuzzy_search_ocr(q, root_id, limit=10)
        except Exception:
            extra = []
        have = {i["file_id"] for i in items}
        for e in extra:
            if e["file_id"] in have:
                continue
            items.append(e)

    total = len(items)
    page = items[offset: offset + limit]
    return {
        "total": total,
        "took_ms": round((time.time() - t0) * 1000, 1),
        "items": page,
        "mode": mode,
        "query": q,
    }
