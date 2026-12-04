# 本地检索工作台

Windows 上的**本地文件全文检索工具**。不是搜文件名——是搜正文，直接告诉你「哪个文件、第几页、页内哪个位置」，并在页面图上把命中的字框出来。扫描件打开即自动识别文字。全流程离线，只监听 `127.0.0.1`，数据不出本机。

![命中定位示例](assets/hit-highlight-demo.png)

> 一份海绵城市导则的页面，23 处「海绵城市」全部被精确框住。坐标来自 PDF 字符框，与提取文本同源，因此不存在文本层错位。

---

## 和 Everything / dnGrep 有什么不同

| | Everything | dnGrep | 本项目 |
|---|---|---|---|
| 搜文件名 | ✅ 极快 | ✅ | ✅ |
| 搜文件正文 | ❌ | ✅ | ✅ |
| **定位到页 / 段落 / 单元格** | ❌ | 只给行号 | ✅ 页码 + 页内高亮 |
| 扫描件 OCR | ❌ | 需外挂 | ✅ 内置，打开即识别 |
| 中文两字词检索 | — | ⚠️ 部分方案失效 | ✅ 自切 bigram |

核心差异是最后两点：**能跳过去、能看见**。检索结果不是一个文件列表，而是可以直接翻到那一页、看到那句话被框在哪里。

---

## 支持的内容

| 类型 | 正文检索 | 定位粒度 |
|---|---|---|
| PDF（文字版） | ✅ | 页码 + 页内字符框高亮 |
| PDF（扫描件） | ✅ 打开即自动 OCR | 页码 + 行级高亮 |
| Word（docx / doc） | ✅ | 段落号 |
| Excel（xlsx / xls） | ✅ | 工作表 + 单元格 |
| PPT（pptx） | ✅ | 幻灯片 |
| 纯文本 / Markdown / HTML / CSV | ✅ | 段落块 |
| CAD（dwg）、压缩包、图片 | 仅文件名 | — |
| 大开幅图纸 PDF | 默认只索引文件名 | 可按根目录开启 |

![扫描件OCR定位示例](assets/ocr-highlight-demo.png)

> 扫描件 OCR 后同样能画出行级高亮：系统 OCR 返回每行的包围盒，存库后即可渲染。

## 功能

- **多根目录**：可添加多个文件夹或整块磁盘，顶栏一点切换，索引各自独立
- **自动增量**：启动 1 分钟后、之后每 30 分钟自动扫描，新增/修改的文件自动进索引
- **批量识别**：「🔍 识别全部扫描件文字」把整个目录的未识别扫描件排队跑完，3 路并行约 10 页/秒
- **容错检索**：OCR 认错字导致整词失配时，自动放宽一个相邻字对再查，结果标「近似」
- **桌面客户端**：WebView2 原生窗口，无浏览器、无地址栏、无黑框
- **单实例**：重复双击不会多开，把已有窗口拉到前台
- **原生文件夹选择**：点「添加文件夹」弹的是 Windows 原生「浏览文件夹」

---

## 快速开始

### 方式一：直接下载可执行版

到 [Releases](../../releases) 下载 `local-search-workbench-v1.3.0-win64.zip`（约 57 MB），解压到有写入权限的目录（如 `D:\工具\`），双击 `本地检索工作台.exe`。

- 不需要 Python、不需要联网、不需要管理员权限
- 不要放在 `C:\Program Files`（无写入权限，索引存不下）
- 索引数据在程序目录的 `data\`，删掉即清空检索记录，原始文件不受影响
- 未做数字签名，个别杀毒软件可能误报，需加信任
- 启动失败会弹窗说明原因，并写入 `logs\startup.log`

### 方式二：从源码运行

需要 Python 3.11+ 与 Windows 10/11。

```bat
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python run.py
```

`run.py` 打开客户端窗口；`python -m app.main` 或双击 `start.bat` 走浏览器模式（`http://127.0.0.1:8765`）。

桌面窗口依赖 **WebView2 运行时**——装过 Edge 的 Win10/11 都自带。缺失时程序会自动降级为浏览器打开并提示。

### 自己打包 exe

```bat
.venv\Scripts\python -m PyInstaller --noconfirm --distpath dist --workpath build packaging\app.spec
```

产物在 `dist\本地检索工作台\`，整个目录即为绿色版。

### 离线机器部署

有网机器上 `pip download -r requirements.txt -d vendor`，拷过去后：

```bat
pip install --no-index --find-links vendor -r requirements.txt
```

前端不引用任何 CDN，`web/` 内资源全部本地化。

---

## 技术设计

**1. 中文用 bigram，不用 trigram。** SQLite FTS5 的 `trigram` 分词器要求 ≥3 字符，两字词（水厂、管网、沅陵）全部失配。改为自切 bigram 后正常，且能反查原文位置——这正是页内定位的基础。

**2. 高亮坐标来自 pypdfium2 的字符框**，与提取文本同源，不做前端文本层对齐，因此不会偏位。

**3. 召回流与定位流分开。** FTS 只负责找候选文件，命中偏移由 Python 在原文精查——因为 FTS5 不提供字符偏移量。

**4. OCR 走独立子进程。** WinRT 的系统 OCR 组件在服务进程内调用会段错误（无堆栈），隔离成 `exe --ocr-worker` 子进程后既稳定又能实时上报进度。子进程崩溃不影响服务。

**5. 图纸按开幅排除。** 大开幅（>900pt）且文字稀疏的 PDF 不建正文索引，否则 400 多页图纸能把索引拖慢十倍。但文件名含「规范/标准/规程/导则/手册」的仍按扫描件处理——这类大开幅文档其实是有检索价值的。

**6. 三级降级不静默失败。** 没控制台时 `sys.stderr` 为 None，会让 uvicorn 的日志配置直接抛异常、服务线程崩掉，表现为「双击闪退」。所有失败出口都会弹窗 + 写 `logs\startup.log`。

技术栈：FastAPI + SQLite FTS5 + pypdfium2 + Windows Media OCR + pywebview（WebView2）。

---

## 目录结构

```
app/
  main.py           HTTP 接口
  desktop.py        桌面客户端（WebView2 窗口、启动保护、单实例）
  indexer.py        扫描、增量索引、进度
  extract.py        PDF / Office / 文本提取与分类
  search.py         FTS 召回 + 精查 + OCR 容错
  viewer.py         页渲染、高亮坐标、表格/段落
  ocr.py            OCR 引擎与并行队列
  ocr_worker.py     OCR 子进程
  folder_picker.py  原生文件夹选择框（ctypes 直调 shell32）
  db.py             SQLite 表结构与迁移
  textutil.py       bigram 切分、FTS 查询构造、片段
web/                前端（无构建，改完刷新即生效）
packaging/          PyInstaller 配置、图标、使用说明
assets/             README 配图
run.py              入口（客户端 / OCR 子进程 / 自检）
```

---

## 已知限制

- **OCR 质量取决于原扫描件。** 清晰印刷体基本可用；模糊、多次复印的件换任何引擎都救不回来——信息在扫描环节就丢了。实测 150/200/250/300 DPI 加对比度、锐化、Otsu 二值化对模糊件均无实质改善。
- **仅支持 Windows。** 依赖 WinRT OCR、win32 API、WebView2。
- **只做单机。** 一个进程一个索引库，无多用户、无权限模型。
- **未做语义检索。** 纯字面匹配，同义词不会自动命中。
- **未做数字签名。** 首次运行可能被杀软拦一下。

## 开发记录

各里程碑的验收数据、被推翻的设计假设、实测踩到的坑，都记录在仓库外的本地文档中，不随代码发布。

## 许可证

[MIT](LICENSE)
