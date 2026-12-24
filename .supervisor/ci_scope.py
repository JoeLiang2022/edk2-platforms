# ruff: noqa
# flake8: noqa
# pylint: skip-file
"""依 PR 改到的檔案決定驗收範圍（寫進各 repo 的 .supervisor/ci_scope.py）。

Joe 2026-12-24 同意：用改到的檔案分類（分支名稱不可靠），
只跑相關的驗收步驟和瀏覽器測試。Chromium CQ 的路徑規則、Zuul files、
Bazel／Nx affected 也是同樣的做法。規則寫在 repo 的
.supervisor/ci-scope.toml：

  always = ["安裝 JS 相依"]       # 有任何步驟要跑就先跑這些

  [[area]]
  name = "文件"
  paths = ["**/*.md", "docs/**"]
  skip = ["docs/map/**"]          # 這些路徑不算這一類
  steps = []                       # 不跑驗收

  [[area]]
  name = "地圖資料"
  paths = ["public/map/**"]
  steps = ["單元測試", "瀏覽器測試"]
  e2e = ["memory_soak", "hik"]     # 瀏覽器測試只跑名稱含這些字的

安全網：
- 一個檔案依序比對，第一個符合的類別算數；任何檔案不屬於
  任何類別 → 全部都跑。
- steps = "all" 的類別（驗收設定）→ 全部都跑。
- main 的驗收、沒有規則檔、看不到變更清單 → 全部都跑。
只用標準函式庫；總管和容器內的執行器共用這一份。
"""
import json
import re

SCOPE_PATH = ".supervisor/ci-scope.toml"
ALL = "all"
MAX_FILES = 300  # GitHub compare API 最多回 300 個檔：滿了就當看不全


def _regex(pattern):
    """glob → regex：** 跨資料夾、* 和 ? 不跨。"""
    out, i = "", 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif c == "*":
            out, i = out + "[^/]*", i + 1
        elif c == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(c), i + 1
    return re.compile(out + r"\Z")


def _list(value):
    if value == ALL:
        return ALL
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value or []]


def parse(text):
    """ci-scope.toml 的內容 → 規則。格式錯就丟 ValueError。"""
    import tomllib
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{SCOPE_PATH} 格式錯誤：{error}")
    areas = []
    for raw in data.get("area") or []:
        if not raw.get("name") or not raw.get("paths"):
            raise ValueError(f"{SCOPE_PATH} 的 area 要有 name 和 paths")
        areas.append({
            "name": str(raw["name"]),
            "paths": [_regex(p) for p in _list(raw["paths"])],
            "skip": [_regex(p) for p in _list(raw.get("skip"))],
            "steps": _list(raw.get("steps", ALL)),
            "e2e": _list(raw.get("e2e", ALL)),
        })
    return {"always": _list(data.get("always")), "areas": areas}


def area_of(rules, path):
    """這個檔案屬於哪一類；都不屬於回 None。"""
    for area in rules["areas"]:
        if any(r.match(path) for r in area["paths"]) and \
                not any(r.match(path) for r in area["skip"]):
            return area
    return None


def everything(reason):
    return {"steps": ALL, "e2e": ALL, "areas": [], "reason": reason}


def select(rules, files):
    """變更檔案 → {steps, e2e, areas, reason}。steps／e2e 是 "all" 或清單。"""
    files = [f for f in files or [] if f]
    if rules is None:
        return everything("沒有範圍規則")
    if not files:
        return everything("看不到變更的檔案")
    if len(files) >= MAX_FILES:
        return everything(f"變更超過 {MAX_FILES} 個檔案，看不全")
    hit, unknown = {}, []
    for path in files:
        area = area_of(rules, path)
        if area is None:
            unknown.append(path)
        else:
            hit.setdefault(area["name"], (area, []))[1].append(path)
    names = [f"{n}（{len(fs)} 檔）" for n, (_, fs) in hit.items()]
    if unknown:
        return {**everything(
            f"{unknown[0]} 等 {len(unknown)} 個檔案不屬於任何類別"),
            "areas": names}
    steps, e2e = [], []
    for area, _ in hit.values():
        if area["steps"] == ALL:
            return {**everything(f"{area['name']}：全部都跑"),
                    "areas": names}
        steps += [s for s in area["steps"] if s not in steps]
        if e2e != ALL:
            if area["e2e"] == ALL:
                e2e = ALL
            else:
                e2e += [k for k in area["e2e"] if k not in e2e]
    if steps:
        steps = [s for s in rules["always"] if s not in steps] + steps
    return {"steps": steps, "e2e": e2e, "areas": names,
            "reason": "、".join(names)}


def encode(selection):
    """給 workflow_dispatch 的 scope 輸入（短 JSON）；全部都跑回 "all"。"""
    if selection["steps"] == ALL:
        return ALL
    return json.dumps({"steps": selection["steps"],
                       "e2e": selection["e2e"],
                       "reason": selection.get("reason", "")[:200]},
                      ensure_ascii=False, separators=(",", ":"))


def decode(text):
    """scope 輸入 → selection；空字串回 None（由執行器自己判斷）。"""
    text = (text or "").strip()
    if not text:
        return None
    if text == ALL:
        return everything("指定全部")
    data = json.loads(text)
    return {"steps": _list(data.get("steps")),
            "e2e": _list(data.get("e2e", ALL)),
            "areas": [], "reason": str(data.get("reason") or "")}


def plan(steps, selection):
    """ci.toml 的步驟 → 要跑的步驟（照原本順序）和略過的名稱。"""
    if selection is None or selection["steps"] == ALL:
        return list(steps), []
    keep = set(selection["steps"])
    run = [s for s in steps if s.get("name") in keep]
    return run, [s.get("name") for s in steps if s.get("name") not in keep]


def _array(items):
    return "[" + ", ".join(json.dumps(i, ensure_ascii=False)
                           for i in items) + "]"


def widen(text, area, steps=(), e2e=()):
    """在 ci-scope.toml 的某一類加上步驟或瀏覽器測試關鍵字（改單行陣列）。
    回傳新內容；找不到那一類或那一行回 None（由人處理）。"""
    blocks = re.split(r"(?m)^(?=\[\[area\]\])", text)
    for i, block in enumerate(blocks):
        found = re.search(r'(?m)^name\s*=\s*"([^"]*)"', block)
        if not block.startswith("[[area]]") or not found \
                or found.group(1) != area:
            continue
        for key, add in (("steps", steps), ("e2e", e2e)):
            if not add:
                continue
            line = re.search(rf"(?m)^{key}\s*=\s*(.*)$", block)
            if not line:
                return None
            raw = line.group(1).split("#")[0].strip()
            if raw == json.dumps(ALL):
                continue  # 已經是全部
            try:
                old = json.loads(raw)
            except ValueError:
                return None
            new = old + [a for a in add if a not in old]
            block = block[:line.start(1)] + _array(new) + \
                block[line.end(1):]
        blocks[i] = block
        return "".join(blocks)
    return None
